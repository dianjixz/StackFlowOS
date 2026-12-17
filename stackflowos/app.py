"""The StackFlowOS runtime: wires kernel, transport, L2, security, projects,
agents and the conversation surface into one process (the sys unit).

Design rule followed here: this module only *composes*; every concept lives in
its own module. Handlers are thin translations between the wire protocol and
those services, and privileged actions (config, rules, approval decisions) are
never callable by worker units over RPC.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import platform
import shutil
import socket
import time
from pathlib import Path
from typing import Any, Callable

from .agents import (AgentSupervisor, TASK_ROLES, TERMINAL_AGENT_STATUSES,
                     ToolExecutor)
from .ai import make_provider
from .config import Config, redact_secrets
from .errors import (BadRequest, Conflict, Denied, NotFound, SfoError,
                     Unauthorized, Unavailable, ValidationError)
from .extensions import (extension_health, extension_units, load_extensions,
                         maybe_await, notify_config, notify_project_closed,
                         start_extensions, stop_extensions)
from .kernel import Context
from .l2 import EventLog, FailureManager, FailurePolicy, LeaseManager, Scheduler, UnitInfo, UnitRegistry
from .memory import MemoryStore
from .protocol import PROTOCOL_VERSION
from .projects import ProjectStore, plan_for
from .projects import onboarding as project_onboarding
from .projects.health import build_report as build_project_health
from .security import (ApprovalBroker, PolicyEngine, Principal,
                       RpcAuthRegistry, project_workspace)
from .session.agent_chat import AgentChatService
from .session.chat import ChatService
from .session.operator import OperatorTools
from .transport import AddressAllocator, HubTransport, socket_dir_for
from .util.logging import get_logger, setup_logging

VERSION = "0.1.0"

#: Operator-only actions.  Worker units are denied these over RPC regardless of
#: the ``src`` they claim; in-process operator/web calls are unaffected.
#: ``rule.*`` is expanded explicitly because the dispatch table is flat.
#: ``agent.kill``/``project.archive`` are *not* here since M5: a lead may do
#: them inside its own project, which ``_authorize_scope`` enforces.  Creating
#: or enumerating projects stays operator-only (no unit may see the global
#: project table).
PRIVILEGED_ACTIONS = {
    "sys.config.set",
    "rule.create", "rule.update", "rule.delete",
    "approval.decide", "approval.list",
    "project.create", "project.list", "project.delete",
    "unit.kill", "unit.allocate",
    "chat.send",
}

#: Task actions that resolve one task.  External units may only touch tasks of
#: their own project; plain workers only the single task bound to their token.
TASK_SCOPED_ACTIONS = frozenset({
    "task.get", "task.update", "task.artifact", "task.note", "task.check",
    "task.claim",
})

#: Fields a unit (lead or worker) may change through ``project.update``.  The
#: rest of the card (name/goal/status/tags/color/degraded) is operator-only.
UNIT_PROJECT_PATCH_FIELDS = frozenset({"brief"})

#: Actions whose handler receives the authenticated principal as a third
#: argument (identity/owner binding: own unit, own lease, own approval).
PRINCIPAL_ACTIONS = frozenset({
    "unit.addresses", "unit.register", "unit.heartbeat", "unit.release",
    "lease.acquire", "lease.renew", "lease.release", "lease.list",
    "approval.status", "approval.use", "approval.claim",
    # ``event.append`` binds the audit provenance to the authenticated unit
    # itself (X2): a caller-supplied ``source`` is never persisted.
    "event.append",
    # ``capability.call`` forwards the live principal so the extension can run
    # the same approval/audit path as an in-process tool call.
    "capability.call",
    # ``project.health`` reports the caller's own agent binding when the call
    # comes from a worker.
    "project.health",
})

#: Event types a remote RPC caller may append (X2, plan §5.2.7).  Workers and
#: agents report lifecycle/tool telemetry through ``event.append``; audit and
#: system types (``approval.*``, ``rule.*``, ``project.*``, ``operator.*``,
#: ``sys.*``) are hub-only and must be produced by the authenticated component
#: that performed the action.  An allowlist is used rather than a denylist so
#: an unknown/new type cannot silently become forgeable.
ALLOWED_RPC_EVENT_TYPES = frozenset({
    "agent.step", "agent.working", "agent.waiting", "agent.failed",
    "agent.blocked", "agent.finished", "agent.terminated", "agent.registered",
    "task.review", "task.blocked",
    "tool.invoked", "tool.result", "tool.failed", "tool.denied",
    "unit.paused",
})

#: Cap for an externally appended event's ``data`` (JSON encoded, UTF-8).
RPC_EVENT_DATA_MAX_BYTES = 64 * 1024


def now_ms() -> int:
    return int(time.time() * 1000)


def _lease_project_id(lease: Any) -> str | None:
    """Return the project a lease belongs to, matched by *exact* id (L2).

    ``project:<id>:<role>`` resources name their owner; any other resource may
    carry one in ``metadata.project_id``.  Everything else is unowned.  Never
    replace this with a substring test: ``"p-1" in json.dumps(resource)`` also
    matched ``project:p-10:lead`` (plan §6.2).
    """
    resource = str(getattr(lease, "resource", "") or "")
    if resource.startswith("project:"):
        parts = resource.split(":", 2)
        return parts[1] if len(parts) > 1 and parts[1] else None
    metadata = getattr(lease, "metadata", None)
    if isinstance(metadata, dict):
        project_id = metadata.get("project_id")
        if isinstance(project_id, str) and project_id:
            return project_id
    return None


class App:
    """Composition root for the hub process."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.paths = config.paths
        self.started_at = now_ms()
        self.version = VERSION
        self._actions: dict[str, Callable[[dict, str], Any]] = {}
        self._rpc_inflight: dict[str, asyncio.Task] = {}
        self._rpc_cache: dict[str, tuple[float, dict]] = {}
        self._bg_tasks: set[asyncio.Task] = set()
        self._aggregator_task: asyncio.Task | None = None
        self._aggregated_signatures: dict[str, tuple] = {}
        self._maintenance_task: asyncio.Task | None = None
        self._stopped = False
        self._lock_fd: int | None = None
        self._assistant_executor: ToolExecutor | None = None
        self._assistant_agent = None
        self.operator = OperatorTools(self)
        # Optional subsystems (capabilities, skills, plugins, MCP, unit
        # control, observability, discovery).  ``load_extensions`` runs after
        # the core services exist; see stackflowos/extensions.py.
        self.extensions: list[Any] = []
        self.log = get_logger("app")
        # Protocol v2 credentials: unit tokens are issued for every spawned
        # worker; operator tokens exist only in this process' memory.
        self.rpc_auth = RpcAuthRegistry(logger=get_logger("security.rpc_auth"))
        self.operator_token: str | None = None

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    @classmethod
    def from_config(cls, config: Config | None = None, *, root: Path | None = None,
                    state_dir: Path | None = None) -> "App":
        return cls(config or Config.load(root=root, state_dir=state_dir))

    async def start(self) -> "App":
        cfg = self.config
        setup_logging("INFO", self.paths.log_file)
        log = self.log
        log.info("booting %s v%s (transport=%s state=%s)",
                 cfg.system.name, self.version, cfg.transport.mode, self.paths.state_dir)

        self.ctx = Context(name="root")
        await self._acquire_hub_lock()
        # Scratch files under tmp/ are excluded from backups and bounded by
        # storage.tmp_keep_days; sweep stale entries once we own the state dir.
        self._cleanup_tmp_dir()
        # Optional transactional backend: when configured, the event log,
        # memory and id counters share one SQLite database (WAL).  JSON stays
        # the default and keeps the historical JSONL/rotation path.
        self.storage_backend = None
        if str(getattr(cfg.storage, "backend", "json")).lower() == "sqlite":
            from .storage import open_backend

            self.storage_backend = open_backend(
                "sqlite", state_dir=self.paths.state_dir,
                sqlite_path=cfg.storage.sqlite_path or None)
        self.eventlog = EventLog(
            self.paths.events_dir, logger=get_logger("events"),
            rotation_bytes=cfg.storage.eventlog_rotate_bytes,
            rotate_keep=cfg.storage.eventlog_rotate_keep,
            backend=self.storage_backend,
        )
        self.allocator = AddressAllocator(
            mode=cfg.transport.mode,
            host=cfg.transport.host,
            run_dir=socket_dir_for(self.paths.run_dir, cfg.transport.mode, log),
            port_pool=(cfg.transport.port_pool_start, cfg.transport.port_pool_end),
            advertise_host=cfg.transport.advertise_host,
            logger=get_logger("address"),
        )
        self.sys_addresses = self.allocator.ensure_sys()
        self.transport = HubTransport(sys_addresses=self.sys_addresses,
                                      timeout=cfg.transport.rpc_timeout_s,
                                      logger=get_logger("transport"))
        # X2: the hub must never turn an unauthenticated PUB frame into an
        # audit record.  Workers append events through the authenticated
        # ``event.append`` RPC instead, so no callback is registered here.
        # The subscriber socket may stay up for future peer fan-out, but a
        # forged PUB frame now reaches no consumer at all.

        self.registry = UnitRegistry(self.ctx, self.eventlog,
                                     offline_after_s=cfg.agents.offline_after_s,
                                     logger=get_logger("registry"))
        self.leases = LeaseManager(
            self.ctx, self.eventlog,
            fencing=cfg.cluster.lease_fencing,
            clock_skew_s=cfg.cluster.lease_clock_skew_s,
            fencing_path=self.paths.state_dir / "state" / "lease_fencing.json",
        )
        self.projects = ProjectStore(
            self.ctx,
            state_path=self.paths.state_dir / "state" / "projects.json",
            counter_path=self.paths.state_dir / "state" / "counters.json",
            events=self.eventlog,
            workspace_root=self.paths.projects_dir,
            backend=self.storage_backend,
        )
        self.policy = PolicyEngine(
            self.ctx, self.eventlog,
            rules_path=self.paths.state_dir / "state" / "rules.json",
            config=cfg.security,
            projects_root=self.paths.projects_dir,
            # Attached projects live outside projects_root.  Risk and approval
            # path scopes must use the project's recorded workspace, not the
            # managed path that was never created (otherwise every read in an
            # attached workspace escalates to high risk).
            workspace_resolver=self._resolve_project_workspace,
        )
        self.approvals = ApprovalBroker(
            self.ctx, self.policy, self.eventlog,
            approvals_path=self.paths.state_dir / "state" / "approvals.json",
            approval_ttl_s=cfg.security.approval_ttl_s,
            grant_ttl_s=cfg.security.grant_ttl_s,
            preview_store_chars=cfg.security.preview_store_chars,
        )
        self.memory = MemoryStore(
            self.paths.state_dir / "state" / "memory",
            max_project_bytes=cfg.security.memory_max_bytes,
            max_total_bytes=cfg.security.memory_max_total_bytes,
            max_projects=cfg.security.memory_max_projects,
            logger=get_logger("memory"),
            backend=self.storage_backend,
        )
        # A corrupt project file (or the legacy memory.json) is quarantined by
        # the store instead of aborting startup; surface it as an audit event.
        for report in self.memory.drain_corruptions():
            self.eventlog.append(
                "memory.corrupt", dict(report), source="sys",
                project_id=report.get("project_id"))
        self.scheduler = Scheduler(self.registry)
        if hasattr(self.scheduler, "bind_leases"):
            self.scheduler.bind_leases(self.leases)
        self.supervisor = AgentSupervisor(
            self.ctx,
            registry=self.registry,
            allocator=self.allocator,
            eventlog=self.eventlog,
            config=cfg.agents,
            sys_rpc=self.sys_addresses.rpc,
            state_dir=self.paths.state_dir,
            root=self.paths.root,
            control=self._control_unit,
            token_issuer=self.rpc_auth.issue_unit,
            token_revoker=self.rpc_auth.revoke,
            logger=get_logger("agents"),
        )
        self.supervisor.load()
        self.supervisor.prune_finished(
            keep_days=self._roster_retention_days())
        # No worker from the previous hub process survived the lock handover:
        # rows still claiming spawning/idle/working/waiting are stale and must
        # not occupy capacity, look like active leads, or strand their tasks.
        self._reconcile_stale_agents()
        self.failure = FailureManager(
            self.ctx, self.registry, self.leases, self.eventlog,
            policies={
                "lead": FailurePolicy("lead", "restart", 3, 300.0, 5),
                "aggregator": FailurePolicy("aggregator", "restart", 3, 300.0, 5),
                "assistant": FailurePolicy("assistant", "ignore"),
                "coder": FailurePolicy("coder", "restart", 2, 180.0, 5),
                "architect": FailurePolicy("architect", "restart", 2, 180.0, 5),
                "tester": FailurePolicy("tester", "restart", 2, 180.0, 5),
                "reviewer": FailurePolicy("reviewer", "restart", 2, 180.0, 5),
                "researcher": FailurePolicy("researcher", "restart", 2, 180.0, 5),
            },
            restart_cb=self.supervisor.restart,
            kill_cb=self._kill_unit_supervisor,
            tick_s=2.0,
        )

        self._register_actions()
        await self.transport.start()
        self.ctx.on("unit.offline", self._on_unit_offline)
        await self.failure.start()
        self.unit_lease_ttl_s = max(30, int(cfg.agents.offline_after_s * 3))
        self._start_aggregation_loop(cfg.agents.aggregator_interval_s)
        self._start_maintenance_loop()

        self.provider = make_provider(cfg.llm)
        # Token/cost accounting is process-wide: attach the hub's state dir and
        # event sink so usage survives provider rebuilds and config patches.
        from .ai.llm import attach_runtime

        attach_runtime(self.provider, self)
        self.chat = ChatService(
            self.ctx, self.eventlog, app=self,
            provider=self.provider,
            state_path=self.paths.state_dir / "state" / "chat.json",
            logger=get_logger("chat"),
        )
        await self.chat.start()

        # Per-agent conversations (opened from the Agent app).  They share the
        # live provider, role prompts, tool executor and approval broker with
        # worker agents, but persist a thread per roster agent instead of
        # running a second process.
        self.agent_chat = AgentChatService(
            self.ctx, self.eventlog, app=self, provider=self.provider,
            state_dir=self.paths.state_dir,
            logger=get_logger("agent_chat"),
        )
        await self.agent_chat.start()

        # Optional subsystems are built after the core services exist and
        # before the hub announces readiness.  A broken extension is logged
        # and skipped instead of blocking boot (extensions.load_extensions).
        self.extensions = load_extensions(self)
        await start_extensions(self.extensions)

        self._cancel_orphan_approvals()
        self.eventlog.append("sys.booted", {
            "version": self.version,
            "transport": cfg.transport.mode,
            "host": cfg.system.host_label,
            "web_port": cfg.web.port,
            "sys_rpc": self.sys_addresses.rpc,
            "sys_events": self.sys_addresses.events,
        }, source="sys")
        self.eventlog.append("sys.ready", {
            "units": len(self.unit_cards()),
            "extensions": [str(getattr(ext, "name", "?"))
                           for ext in self.extensions],
            "llm_provider": str(getattr(self.provider, "name", "")),
            "llm_model": str(getattr(self.provider, "model", "")),
        }, source="sys")
        # A priority queue restored from agents.json has no other caller: it
        # would sit until the next spawn/finish/config event, so parked spawns
        # from before the restart would never run.  Re-arm it once every
        # subsystem (allocator, transport, extensions) is up.
        self._resume_agent_queue()
        log.info("hub ready: rpc=%s events=%s web=%s",
                 self.sys_addresses.rpc, self.sys_addresses.events, cfg.web.port)
        return self

    def _resume_agent_queue(self) -> dict:
        """Boot hook: drain spawns parked by the previous hub process."""
        supervisor = getattr(self, "supervisor", None)
        resume = getattr(supervisor, "resume_queue", None)
        if supervisor is None or not callable(resume):
            return {}
        try:
            result = resume()
        except Exception:  # a broken queue snapshot must not block boot
            self.log.exception("cannot resume the agent dispatch queue")
            return {}
        return result if isinstance(result, dict) else {}

    def _roster_retention_days(self) -> float:
        """Terminal roster retention window in days (``0`` disables pruning)."""
        agents_cfg = getattr(self.config, "agents", None)
        raw = getattr(agents_cfg, "roster_retention_days", 7.0)
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 7.0

    def _cleanup_tmp_dir(self) -> list[str]:
        """Sweep stale top-level entries under ``paths.tmp_dir`` on boot.

        ``tmp/`` is excluded from backups and used for scratch files; removing
        entries older than ``storage.tmp_keep_days`` keeps it bounded.  The
        helper skips symlinks and swallows errors, so cleanup can never block
        startup.
        """
        storage_cfg = getattr(self.config, "storage", None)
        raw = getattr(storage_cfg, "tmp_keep_days", 7.0)
        try:
            keep_days = max(0.0, float(raw))
        except (TypeError, ValueError):
            keep_days = 7.0
        if keep_days <= 0:
            return []
        try:
            from .observability.backup import cleanup_scratch

            removed = cleanup_scratch(self.paths.tmp_dir, keep_days=keep_days)
        except Exception:  # pragma: no cover - cleanup is best effort
            self.log.warning("tmp directory cleanup failed", exc_info=True)
            return []
        if removed:
            self.log.info("pruned %d stale tmp entr%s under %s: %s",
                          len(removed),
                          "y" if len(removed) == 1 else "ies",
                          self.paths.tmp_dir, ", ".join(removed[:10]))
        return removed

    @staticmethod
    def aggregation_signature(project: Any, tasks: list[Any]) -> tuple:
        """What makes a new summary necessary: task identity/status changes."""
        return (
            str(getattr(project, "status", "")),
            tuple((str(getattr(task, "id", "")),
                   str(getattr(task, "status", "")),
                   int(getattr(task, "updated_at", 0) or 0))
                  for task in tasks),
        )

    def _start_aggregation_loop(self, interval_s: float) -> None:
        """Periodically run one aggregation agent per active project."""
        if interval_s <= 0:
            return

        async def loop() -> None:
            while not self._stopped:
                await asyncio.sleep(max(30.0, float(interval_s)))
                if self._stopped:
                    return
                try:
                    self.supervisor.prune_finished(
                        keep_days=self._roster_retention_days())
                    for project in self.projects.list():
                        if project.status not in ("active", "review", "degraded"):
                            continue
                        tasks = self.projects.task_list(project_id=project.id)
                        if tasks == []:
                            continue
                        signature = self.aggregation_signature(project, tasks)
                        if self._aggregated_signatures.get(project.id) == signature:
                            continue
                        running = [a for a in self.supervisor.list(project_id=project.id)
                                   if a.role == "aggregator"
                                   and a.status not in ("done", "blocked", "failed", "dead")]
                        if running:
                            continue
                        try:
                            await self.supervisor.spawn(
                                "aggregator", project.id,
                                reason="task_changed")
                            # Only re-summarise when the task shape actually
                            # changed; otherwise a finished aggregator would
                            # respawn every interval forever.
                            self._aggregated_signatures[project.id] = signature
                        except SfoError:
                            self.log.debug("scheduled aggregator skipped for %s",
                                           project.id)
                except Exception:
                    self.log.exception("aggregation loop iteration failed")

        self._aggregator_task = asyncio.create_task(loop(), name="aggregation-loop")

    async def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self.log.info("shutting down")
        if self._aggregator_task is not None:
            self._aggregator_task.cancel()
            try:
                await self._aggregator_task
            except (asyncio.CancelledError, Exception):
                pass
            self._aggregator_task = None
        if self._maintenance_task is not None:
            self._maintenance_task.cancel()
            try:
                await self._maintenance_task
            except (asyncio.CancelledError, Exception):
                pass
            self._maintenance_task = None
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        # ``start()`` may fail before all services exist (the hub lock is
        # acquired first, for example).  Stopping a half-built App must be a
        # no-op for the missing pieces instead of an AttributeError.
        supervisor = getattr(self, "supervisor", None)
        if supervisor is not None:
            try:
                for agent in supervisor.list():
                    if agent.status not in ("done", "blocked", "failed", "dead"):
                        await supervisor.kill(agent.id, reason="hub_shutdown")
            except Exception:
                self.log.exception("failed to stop agents")
            close_supervisor = getattr(supervisor, "close", None)
            if callable(close_supervisor):
                try:
                    await maybe_await(close_supervisor())
                except Exception:
                    self.log.exception("agent supervisor close failed")
        failure = getattr(self, "failure", None)
        if failure is not None:
            try:
                await failure.stop()
            except Exception:
                self.log.exception("failure manager stop failed")
        chat = getattr(self, "chat", None)
        if chat is not None:
            try:
                await chat.stop()
            except Exception:
                self.log.exception("chat stop failed")
        if getattr(self, "agent_chat", None) is not None:
            try:
                await self.agent_chat.stop()
            except Exception:
                self.log.exception("agent chat stop failed")
        if getattr(self, "extensions", None) is not None:
            try:
                await stop_extensions(self.extensions)
            except Exception:
                self.log.exception("extension shutdown failed")
        eventlog = getattr(self, "eventlog", None)
        if eventlog is not None:
            try:
                eventlog.append("sys.shutdown", {}, source="sys")
            except Exception:
                pass
        transport = getattr(self, "transport", None)
        if transport is not None:
            try:
                await transport.stop()
            except Exception:
                self.log.exception("transport stop failed")
        allocator = getattr(self, "allocator", None)
        if allocator is not None:
            try:
                allocator.cleanup()
            except Exception:
                self.log.exception("allocator cleanup failed")
        if eventlog is not None:
            try:
                result = eventlog.close()
                if hasattr(result, "__await__"):
                    await result
            except Exception:
                pass
        backend = getattr(self, "storage_backend", None)
        if backend is not None:
            try:
                backend.close()
            except Exception:
                self.log.exception("storage backend close failed")
        ctx = getattr(self, "ctx", None)
        if ctx is not None:
            try:
                await ctx.dispose()
            except Exception:
                self.log.exception("context dispose failed")
        rpc_auth = getattr(self, "rpc_auth", None)
        if rpc_auth is not None:
            rpc_auth.revoke_all()
        self._release_hub_lock()

    # ------------------------------------------------------------------
    # single-hub lock
    # ------------------------------------------------------------------
    async def _acquire_hub_lock(self) -> None:
        """Prevent two hubs from sharing one state directory.

        Overlapping hubs would unlink each other's IPC sockets on shutdown
        (the old process cleans up paths that a new process already rebound).
        A POSIX flock is released by the kernel when the process dies, so a
        stale lock file is harmless.

        With ``cluster.standby=true`` this process is a cold standby: it waits
        for the lock instead of failing, then boots against the same state
        directory when the active hub exits.  That is process-level failover,
        not consensus -- there is no quorum, no replication and a short
        unavailability window while the standby finishes booting.
        """
        lock_path = self.paths.run_dir / "hub.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            raise Unavailable(f"cannot open hub lock {lock_path}: {exc}") from exc
        standby = bool(getattr(self.config.cluster, "standby", False))
        poll_s = max(0.25, float(getattr(self.config.cluster,
                                         "standby_poll_s", 2.0)))
        waited_s = 0.0
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if not standby:
                    os.close(fd)
                    raise Unavailable(
                        f"another StackFlowOS hub is using {self.paths.state_dir}") from exc
                if waited_s % 60.0 < poll_s:
                    self.log.info(
                        "hub lock is held; standing by for %s (%.0fs)",
                        self.paths.state_dir, waited_s)
                await asyncio.sleep(poll_s)
                waited_s += poll_s
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode("ascii"))
        self._lock_fd = fd
        if waited_s:
            self.log.info("standby acquired the hub lock after %.0fs", waited_s)
            try:
                self.eventlog.append("sys.standby.promoted", {
                    "waited_s": int(waited_s), "pid": os.getpid(),
                }, source="sys")
            except Exception:
                # EventLog is constructed after the lock; promotion is still
                # recorded by sys.booted once start completes.
                pass

    def _release_hub_lock(self) -> None:
        fd, self._lock_fd = self._lock_fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # RPC dispatch
    # ------------------------------------------------------------------
    def _register_actions(self) -> None:
        self._actions = {
            "sys.ping": self._sys_ping,
            "sys.info": self._sys_info,
            "sys.hwinfo": self._sys_hwinfo,
            "sys.config.get": self._sys_config_get,
            "sys.config.set": self._sys_config_set,
            "sys.stats": self._sys_stats,
            "unit.allocate": self._unit_allocate,
            "unit.addresses": self._unit_addresses,
            "unit.register": self._unit_register,
            "unit.heartbeat": self._unit_heartbeat,
            "unit.release": self._unit_release,
            "unit.list": self._unit_list,
            "unit.kill": self._unit_kill,
            "lease.acquire": self._lease_acquire,
            "lease.renew": self._lease_renew,
            "lease.release": self._lease_release,
            "lease.list": self._lease_list,
            "approval.request": self._approval_request,
            "approval.status": self._approval_status,
            "approval.use": self._approval_use,
            "approval.claim": self._approval_claim,
            "approval.list": self._approval_list,
            "approval.decide": self._approval_decide,
            "rule.list": self._rule_list,
            "rule.create": self._rule_create,
            "rule.update": self._rule_update,
            "rule.delete": self._rule_delete,
            "project.create": self._project_create,
            "project.list": self._project_list,
            "project.get": self._project_get,
            "project.health": self._project_health,
            "project.update": self._project_update,
            "project.archive": self._project_archive,
            "project.delete": self._project_delete,
            "task.create": self._task_create,
            "task.list": self._task_list,
            "task.get": self._task_get,
            "task.claim": self._task_claim,
            "task.update": self._task_update,
            "task.artifact": self._task_artifact,
            "task.note": self._task_note,
            "task.check": self._task_check,
            "agent.register": self._agent_register,
            "agent.update": self._agent_update,
            "agent.finish": self._agent_finish,
            "agent.spawn": self._agent_spawn,
            "agent.kill": self._agent_kill,
            "agent.list": self._agent_list,
            "capability.call": self._capability_call,
            "event.append": self._event_append,
            "event.since": self._event_since,
            "memory.get": self._memory_get,
            "memory.list": self._memory_list,
            "memory.set": self._memory_set,
            "chat.send": self._chat_send,
        }
        for action, handler in self._actions.items():
            self.transport.register_action(action, self._make_env_handler(action, handler))

    RPC_CACHE_TTL_S = 300.0
    RPC_CACHE_MAX = 2000

    def _make_env_handler(self, action: str, handler):
        async def handle(env):
            # Authenticate *before* anything else: protocol v1 clients and
            # missing/forged tokens are rejected with 401, and the replay
            # cache is keyed by the authenticated principal (``src`` is
            # self-reported and must never influence deduplication).
            principal = self._authenticate_env(env)
            # RPC retries reuse the envelope id. Non-idempotent actions
            # (agent.spawn, project.create, ...) must be executed once: join
            # the in-flight task of the first attempt and replay its result.
            key = f"{principal.kind}:{principal.id}|{env.id}"
            cached = self._rpc_cache.get(key)
            now = time.time()
            if cached is not None and cached[0] > now - self.RPC_CACHE_TTL_S:
                return cached[1]
            task = self._rpc_inflight.get(key)
            if task is None:
                data = env.data if isinstance(env.data, dict) else {}
                task = asyncio.create_task(
                    self.handle_rpc_action(action, data, src=env.src,
                                           external=True, principal=principal))
                self._rpc_inflight[key] = task

                def _done(t: asyncio.Task, key: str = key) -> None:
                    self._rpc_inflight.pop(key, None)

                task.add_done_callback(_done)
            try:
                result = await task
            except BaseException:
                raise
            payload = result if isinstance(result, dict) else {"value": result}
            if len(self._rpc_cache) > self.RPC_CACHE_MAX:
                cutoff = now - self.RPC_CACHE_TTL_S
                self._rpc_cache = {k: v for k, v in self._rpc_cache.items()
                                   if v[0] > cutoff}
                if len(self._rpc_cache) > self.RPC_CACHE_MAX:
                    self._rpc_cache.clear()
            self._rpc_cache[key] = (now, payload)
            return payload
        return handle

    def _authenticate_env(self, env) -> Principal:
        """Derive the caller principal from an external envelope (or raise 401).

        ``Envelope.src`` never participates: protocol v2 requires a valid
        ``auth`` mapping, and only the token registry decides identity.
        """
        version = int(getattr(env, "v", 0) or 0)
        if version != PROTOCOL_VERSION:
            raise Unauthorized(
                f"unsupported rpc protocol version {version!r}; "
                f"this hub requires v{PROTOCOL_VERSION}")
        if getattr(env, "auth", None) is None:
            raise Unauthorized("rpc auth required (protocol v2)")
        return self.rpc_auth.verify(env.auth)

    def _authorize(self, principal: Principal, action: str) -> None:
        """Deny operator-only actions to units (``src`` is not consulted)."""
        if principal.is_operator or principal.kind == "sys":
            return
        if action in PRIVILEGED_ACTIONS:
            raise Denied(f"{action} is an operator action; worker units may not call it")
        if not principal.is_unit:
            raise Denied(f"unsupported rpc principal kind: {principal.kind!r}")

    def _bind_external(self, principal: Principal, action: str,
                       data: dict) -> dict:
        """Bind identity-bearing fields to the authenticated principal.

        A unit may only speak for itself: ``work_id``/``unit_id``, lease
        holders and approval principals are forced to the connection's
        principal, and an explicit mismatch is denied (not silently ignored).
        ``data["principal"]`` is never trusted.
        """
        if principal.is_unit:
            if action in ("unit.addresses", "unit.register",
                          "unit.heartbeat", "unit.release"):
                claimed = data.get("work_id")
                if claimed is not None and str(claimed) != principal.id:
                    raise Denied(
                        f"{principal.id} may not act for unit {claimed!r}")
                data["work_id"] = principal.id
            elif action == "agent.register":
                claimed = data.get("unit_id")
                if claimed is not None and str(claimed) != principal.id:
                    raise Denied(
                        f"{principal.id} may not register an agent for {claimed!r}")
                data["unit_id"] = principal.id
            elif action == "approval.request":
                claimed = data.get("principal")
                actual = principal.identity
                if claimed and str(claimed) != actual:
                    raise Denied(
                        f"{principal.id} may not request approvals as {claimed!r}")
                data["principal"] = actual
            elif action in ("lease.acquire", "lease.renew", "lease.release",
                            "lease.list"):
                claimed = data.get("holder")
                if claimed is not None and str(claimed) != principal.id:
                    raise Denied(
                        f"{principal.id} may not act on leases of {claimed!r}")
                data["holder"] = principal.id
        elif principal.is_operator:
            if action == "approval.request":
                claimed = data.get("principal")
                if claimed and str(claimed) != principal.identity:
                    raise Denied(
                        f"operator may not request approvals as {claimed!r}")
                data["principal"] = principal.identity
        return data

    # ------------------------------------------------------------------
    # resource scopes (M5)
    # ------------------------------------------------------------------
    def _authorize_scope(self, principal: Principal, action: str,
                         data: dict) -> dict:
        """Enforce project/task/agent resource ranges for external units.

        H3 bound *identity* (work_id/lease holder/approval principal); this
        layer adds *scope* (plan §5.2.5/§5.2.6): a unit only sees and mutates
        the project its credential was issued for, a plain worker only the one
        task it was spawned for, and only a lead may create tasks, spawn/kill
        agents or archive its own project.  Operators and in-process (``sys``)
        callers keep the global view.  ``data`` is mutated and returned so the
        handler never sees a caller-chosen project/src.
        """
        if principal.is_operator or principal.kind == "sys":
            return data
        if not principal.is_unit:
            raise Denied(f"unsupported rpc principal kind: {principal.kind!r}")

        if action == "task.list":
            return self._force_own_project(principal, data)
        if action in TASK_SCOPED_ACTIONS:
            return self._scope_task(principal, action, data)
        if action == "task.create":
            return self._scope_task_create(principal, data)
        if action == "agent.spawn":
            return self._scope_agent_spawn(principal, data)
        if action == "agent.kill":
            return self._scope_agent_kill(principal, data)
        if action in ("agent.register", "agent.update", "agent.finish"):
            return self._scope_agent_identity(principal, action, data)
        if action == "agent.list":
            return self._force_own_project(principal, data)
        if action == "event.append":
            # The hub assigns audit provenance: a unit cannot emit events for
            # another project nor forge an agent/unit source string.  Event
            # *type* whitelisting is X2, not M5.
            data["project_id"] = principal.project_id
            data["source"] = (f"agent:{principal.agent_id}"
                              if principal.agent_id
                              else f"unit:{principal.id}")
            return data
        if action == "event.since":
            return self._force_own_project(principal, data)
        if action in ("memory.get", "memory.list", "memory.set"):
            return self._force_own_project(principal, data)
        if action == "project.health":
            return self._force_own_project(principal, data)
        if action == "unit.list":
            # The registry filter is the only view a unit gets: no global
            # enumeration of other projects' processes.
            data["project_id"] = self._require_own_project(principal)
            return data
        if action in ("project.get", "project.update"):
            return self._scope_project(principal, action, data)
        if action == "project.archive":
            return self._scope_project_archive(principal, data)
        return data

    def _require_own_project(self, principal: Principal) -> str:
        """Resolve the unit's effective project from its owning task.

        The token's ``project_id`` is an admission-time hint.  Workers can be
        registered before their task binding is known, and an older supervisor
        record may still carry a stale project after a task is moved.  The
        task is the resource the worker was actually spawned for, so its
        project is authoritative whenever that binding exists.
        """
        task_id = self._principal_task_id(principal)
        if task_id:
            task = self.projects.task_get(str(task_id))
            if task.project_id:
                return str(task.project_id)
        project_id = principal.project_id
        if project_id:
            return str(project_id)
        raise Denied(f"{principal.id} has no project scope")

    def _resolve_project_ref(self, ref: str) -> str:
        """Map a project id *or* a unique project name to its id.

        Models copy ``project.name`` into tools whose schema says
        ``project_id`` (the agent state blob shows both fields).  Comparing the
        raw string denied a harmless slip and the run died with
        ``DENIED: <id> may not access project 'StackFlowOS'`` -- every retry of
        the same call failed the same way, so a whole task was blocked by a
        naming mix-up.  Resolve names case-insensitively, and only when
        unambiguous; anything else is returned unchanged so the caller still
        denies it.
        """
        value = str(ref or "").strip()
        if not value:
            return value
        try:
            return str(self.projects.get(value).id)
        except SfoError:
            pass
        wanted = value.lower()
        try:
            candidates = self.projects.list()
        except SfoError:
            return value
        hits = [str(project.id) for project in candidates
                if str(getattr(project, "name", "") or "").strip().lower()
                == wanted]
        return hits[0] if len(hits) == 1 else value

    def _force_own_project(self, principal: Principal, data: dict) -> dict:
        """Force ``data['project_id']`` to the unit's project (403 on another).

        A request naming the unit's *own* project by name (or by an alias that
        resolves to it) is accepted and rewritten to the canonical id, so the
        handler below only ever sees one spelling.
        """
        own = self._require_own_project(principal)
        requested = data.get("project_id")
        if requested is not None and str(requested) != own:
            if self._resolve_project_ref(str(requested)) != own:
                raise Denied(
                    f"{principal.id} may not access project {requested!r}; "
                    f"its scope is {own!r}")
        data["project_id"] = own
        return data

    def _principal_task_id(self, principal: Principal) -> str | None:
        """The single task a plain worker may touch (credential or roster)."""
        if principal.task_id:
            return str(principal.task_id)
        if not principal.agent_id:
            return None
        try:
            agent = self.supervisor.get(principal.agent_id)
        except SfoError:
            return None
        return agent.task_id

    def _scope_task(self, principal: Principal, action: str,
                    data: dict) -> dict:
        task_id = str(data.get("task_id") or "").strip()
        if not task_id:
            raise BadRequest("task_id required")
        task = self.projects.task_get(task_id)  # 404 for unknown ids
        own_project = self._require_own_project(principal)
        if task.project_id != own_project:
            raise Denied(
                f"{principal.id} may not access task {task.id} of project "
                f"{task.project_id!r}")
        if not principal.is_lead:
            own_task = self._principal_task_id(principal)
            if not own_task or task.id != str(own_task):
                raise Denied(
                    f"{principal.id} may only act on its own task {own_task!r}")
        if action == "task.claim":
            agent_id = principal.agent_id
            if not agent_id:
                raise Denied(f"{principal.id} has no bound agent to claim with")
            claimed = data.get("agent_id")
            if claimed is not None and str(claimed) != str(agent_id):
                raise Denied(
                    f"{principal.id} may not claim for agent {claimed!r}")
            data["agent_id"] = str(agent_id)
        return data

    def _scope_task_create(self, principal: Principal, data: dict) -> dict:
        if not principal.is_lead:
            raise Denied("only a project lead may create tasks")
        data["project_id"] = self._require_own_project(principal)
        return data

    def _scope_agent_spawn(self, principal: Principal, data: dict) -> dict:
        if not principal.is_lead:
            raise Denied("only a project lead may spawn agents")
        role = str(data.get("role") or "")
        if role not in TASK_ROLES:
            raise Denied(
                "lead may only spawn task roles "
                f"({', '.join(TASK_ROLES)}), not {role!r}")
        data["project_id"] = self._require_own_project(principal)
        return data

    def _scope_agent_kill(self, principal: Principal, data: dict) -> dict:
        if not principal.is_lead:
            raise Denied("only a project lead may kill agents")
        agent_id = str(data.get("agent_id") or "").strip()
        if not agent_id:
            raise BadRequest("agent_id required")
        target = self.supervisor.get(agent_id)  # 404 when unknown
        own = self._require_own_project(principal)
        if target.project_id != own:
            raise Denied(
                f"{principal.id} may not kill agent {target.id} of project "
                f"{target.project_id!r}")
        if (target.id == principal.agent_id
                or (target.unit_id and target.unit_id == principal.id)):
            raise Denied("a lead may not kill itself")
        return data

    def _scope_agent_identity(self, principal: Principal, action: str,
                              data: dict) -> dict:
        own_agent = principal.agent_id
        if action == "agent.register":
            # ``_bind_external`` already forced unit_id to the principal id.
            claimed = data.get("agent_id")
            allowed = {principal.id}
            if own_agent:
                allowed.add(str(own_agent))
            if claimed is not None and str(claimed) not in allowed:
                raise Denied(
                    f"{principal.id} may not register agent {claimed!r}")
            requested = data.get("project_id")
            if requested is not None and (
                    self._resolve_project_ref(str(requested))
                    != str(principal.project_id)):
                raise Denied(
                    f"{principal.id} may not register an agent in project "
                    f"{requested!r}")
            if principal.project_id is not None:
                data["project_id"] = str(principal.project_id)
            requested_task = data.get("task_id")
            if requested_task is not None and principal.project_id:
                task = self.projects.task_get(str(requested_task))
                if task.project_id != principal.project_id:
                    raise Denied(
                        f"{principal.id} may not bind to task {task.id} of "
                        f"project {task.project_id!r}")
            return data
        claimed = str(data.get("agent_id") or "")
        if not own_agent:
            raise Denied(f"{principal.id} has no bound agent")
        if claimed != str(own_agent):
            raise Denied(f"{principal.id} may not update agent {claimed!r}")
        if action == "agent.update":
            patch = data.get("patch")
            if isinstance(patch, dict):
                requested = patch.get("project_id")
                if requested is not None and (
                        self._resolve_project_ref(str(requested))
                        != str(principal.project_id)):
                    raise Denied(
                        f"{principal.id} may not move its agent to project "
                        f"{requested!r}")
                requested_task = patch.get("task_id")
                if requested_task is not None:
                    task = self.projects.task_get(str(requested_task))
                    if task.project_id != principal.project_id:
                        raise Denied(
                            f"{principal.id} may not bind to task {task.id} "
                            f"of project {task.project_id!r}")
        return data

    def _scope_project(self, principal: Principal, action: str,
                       data: dict) -> dict:
        data = self._force_own_project(principal, data)
        if action == "project.update":
            patch = data.get("patch")
            if not isinstance(patch, dict):
                raise BadRequest("project patch must be an object")
            extra = sorted(set(patch) - UNIT_PROJECT_PATCH_FIELDS)
            if extra:
                raise Denied(
                    "units may not change project fields "
                    f"{extra}; only 'brief' is allowed")
        return data

    def _scope_project_archive(self, principal: Principal, data: dict) -> dict:
        if not principal.is_lead:
            raise Denied("only a project lead may archive its project")
        return self._force_own_project(principal, data)

    async def handle_rpc_action(self, action: str, data: dict, *, src: str = "sys.0",
                                external: bool = False,
                                principal: Principal | None = None) -> dict:
        """Dispatch one sys action.

        ``external`` marks calls that arrived over the transport: then a
        verified ``principal`` is mandatory, privileged actions are denied to
        units, identity fields are bound to the principal, resource scopes are
        enforced (own project/unit/task), and ``src`` is display-only.
        In-process calls (Web/CLI/chat) pass ``principal=None`` and keep the
        trusted operator path.
        """
        handler = self._actions.get(action)
        if handler is None:
            raise BadRequest(f"unknown action: {action}")
        data = dict(data or {})
        if external:
            if principal is None:
                raise Unauthorized("external rpc requires an authenticated principal")
            self._authorize(principal, action)
            data = self._bind_external(principal, action, data)
            data = self._authorize_scope(principal, action, data)
            if action == "event.append":
                # X2: audit event types and payload size are hub policy, not
                # caller input.  In-process calls (external=False) keep the
                # trusted operator path.
                data = self._validate_event_append(data)
        if action in PRINCIPAL_ACTIONS:
            return await handler(data, src, principal)
        return await handler(data, src)

    def issue_operator_token(self) -> str:
        """Issue an in-memory operator token for the CLI/tests (never saved)."""
        token = self.rpc_auth.issue_operator()
        self.operator_token = token
        return token

    @staticmethod
    def _owner_principal(principal: Principal | None) -> str | None:
        """Owner string used by approval checks (``None`` = operator view)."""
        if principal is None or principal.is_operator:
            return None
        return principal.identity

    async def _control_unit(self, work_id: str, action: str, data: dict | None = None):
        return await self.transport.call(work_id, action, data or {}, timeout=3.0)

    async def _kill_unit_supervisor(self, unit) -> None:
        agent = self._agent_for_unit(unit.work_id)
        if agent is not None:
            try:
                await self.supervisor.kill(agent.id, reason="failure_domain")
                self._release_task_for_agent(
                    agent,
                    doing_reason=("retry: previous agent was reclaimed by the "
                                  "failure domain"),
                    review_reason=("retry: reviewer was reclaimed by the "
                                   "failure domain"))
            except Exception:
                self.log.debug("failure-domain kill failed", exc_info=True)

    # ------------------------------------------------------------------
    # sys.*
    # ------------------------------------------------------------------
    async def _sys_ping(self, data, src):
        return {"ok": True, "ts": now_ms()}

    async def _sys_info(self, data, src):
        return {
            "name": self.config.system.name,
            "version": self.version,
            "host": self.config.system.host_label,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "uptime_s": int(time.time() - self.started_at / 1000),
            "transport": self.config.transport.mode,
            "sys_rpc": self.sys_addresses.rpc,
            "sys_events": self.sys_addresses.events,
            "web_port": self.config.web.port,
            "last_seq": self.eventlog.last_seq,
            "units": self.registry.stats(),
            "llm": {
                "provider": getattr(self.provider, "name", ""),
                "model": getattr(self.provider, "model", ""),
            },
        }

    async def _sys_hwinfo(self, data, src):
        return hwinfo()

    async def _sys_config_get(self, data, src):
        return self.config.public_dict()

    async def _sys_config_set(self, data, src):
        patch = data.get("patch") if isinstance(data.get("patch"), dict) else data
        result = await self.update_config(patch)
        return result

    async def _sys_stats(self, data, src):
        return self.stats()

    async def _capability_call(self, data, src, principal=None):
        """Execute a provider-backed capability (MCP/plugin/external tool).

        The tool catalogue and the actual execution live in the optional
        ``units`` extension; this hub action is only the authenticated bridge
        that worker units use.  The extension is responsible for the approval
        and audit path (fail-closed).  Unit callers are pinned to their own
        project and can never name another project's capability scope.
        """
        name = str(data.get("name") or "").strip()
        if not name:
            raise BadRequest("capability name required")
        args = data.get("args")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise BadRequest("capability args must be an object")
        project_id = data.get("project_id")
        if principal is not None and principal.is_unit:
            project_id = principal.project_id
        for extension in self.extensions:
            call = getattr(extension, "call_capability", None)
            if call is None:
                continue
            result = await maybe_await(call(
                name, args, project_id, principal,
                approval_id=data.get("approval_id")))
            if result is not None:
                return result
        raise NotFound(f"unknown capability: {name!r}")

    # ------------------------------------------------------------------
    # units
    # ------------------------------------------------------------------
    async def _unit_allocate(self, data, src):
        kind = str(data.get("kind") or "").strip()
        if not kind or not all(ch.isalnum() or ch in "-_" for ch in kind):
            raise BadRequest("unit kind must be alphanumeric")
        # Skip ids still referenced by the persisted roster: the allocator's
        # in-memory counter restarts at zero each hub boot, and reusing a
        # historical ``coder.1`` would make ``unit.register`` dedupe onto a
        # dead roster row instead of creating a fresh agent.
        work_id = self.supervisor.fresh_work_id(kind)
        addresses = self.allocator.allocate(work_id)
        # Only operator/in-process callers reach this handler (worker units are
        # denied by PRIVILEGED_ACTIONS); the worker receives the token through
        # SFO_UNIT_TOKEN, never through argv or the wire reply log.
        unit_token = self.rpc_auth.issue_unit(work_id, data.get("project_id"),
                                              role=kind,
                                              agent_id=data.get("agent_id"),
                                              task_id=data.get("task_id"))
        return {
            "work_id": work_id,
            "rpc_address": addresses.rpc,
            "events_address": addresses.events,
            "sys_rpc_address": self.sys_addresses.rpc,
            "sys_events_address": self.sys_addresses.events,
            "transport": self.config.transport.mode,
            "unit_token": unit_token,
        }

    async def _unit_addresses(self, data, src, principal=None):
        work_id = (principal.id if principal is not None and principal.is_unit
                   else str(data.get("work_id") or ""))
        if not work_id:
            raise BadRequest("work_id required")
        addresses = self.allocator.addresses(work_id)
        if addresses is None:
            raise NotFound(f"no allocation for {work_id}")
        return {
            "work_id": work_id,
            "rpc_address": addresses.rpc,
            "events_address": addresses.events,
            "sys_rpc_address": self.sys_addresses.rpc,
            "sys_events_address": self.sys_addresses.events,
            "transport": self.config.transport.mode,
        }

    async def _unit_register(self, data, src, principal=None):
        work_id = (principal.id if principal is not None and principal.is_unit
                   else str(data.get("work_id") or "").strip())
        if not work_id:
            raise BadRequest("work_id required")
        kind = str(data.get("kind") or "worker")
        addresses = self.allocator.addresses(work_id)
        rpc_address = data.get("rpc_address") or (addresses.rpc if addresses else "")
        events_address = data.get("events_address") or (addresses.events if addresses else "")
        info = UnitInfo(
            work_id=work_id,
            kind=kind,
            label=str(data.get("label") or ""),
            project_id=data.get("project_id"),
            pid=int(data["pid"]) if data.get("pid") is not None else None,
            host=str(data.get("host") or self.config.system.host_label),
            transport=str(data.get("transport") or self.config.transport.mode),
            rpc_address=str(rpc_address or ""),
            events_address=str(events_address or ""),
            status="online",
            abilities=list(data.get("abilities") or []),
            hwinfo=dict(data.get("hwinfo") or {}),
            started_at=int(data.get("started_at") or now_ms()),
            last_seen=now_ms(),
            metadata=dict(data.get("metadata") or {}),
        )
        if not info.rpc_address:
            raise BadRequest("rpc_address required (allocate the unit first)")
        self.registry.register(info)
        self.transport.add_unit(info.work_id, info.rpc_address)
        if hasattr(self.supervisor, "note_online"):
            self.supervisor.note_online(info.work_id)
        # A unit holds a renewable lease on its own identity/address. This is
        # the process-level "I occupy this until T" claim that the failure
        # domain releases when the heartbeat stops.
        try:
            self.leases.acquire(f"unit:{info.work_id}", info.work_id,
                                self.unit_lease_ttl_s, renewable=True,
                                metadata={"kind": info.kind,
                                          "project_id": info.project_id})
        except Exception:
            self.log.debug("unit lease acquisition failed for %s", info.work_id,
                           exc_info=True)
        return {"work_id": info.work_id, "registered_at": info.last_seen}

    async def _unit_heartbeat(self, data, src, principal=None):
        work_id = (principal.id if principal is not None and principal.is_unit
                   else str(data.get("work_id") or src))
        unit = self.registry.heartbeat(work_id, stats=data.get("stats"))
        if unit is None:  # pragma: no cover - registry raises in practice
            raise NotFound(f"unit {work_id} not registered")
        try:
            active = self.leases.list(resource=f"unit:{work_id}", active_only=True)
            if active:
                self.leases.renew(active[0].id, work_id, self.unit_lease_ttl_s)
            else:
                self.leases.acquire(f"unit:{work_id}", work_id,
                                    self.unit_lease_ttl_s, renewable=True,
                                    metadata={"kind": unit.kind,
                                              "project_id": unit.project_id})
        except Exception:
            self.log.debug("unit lease renewal failed for %s", work_id,
                           exc_info=True)
        now = now_ms()
        for agent in self.supervisor.list():
            if agent.unit_id == work_id and agent.status not in ("dead", "done", "blocked", "failed"):
                try:
                    self.supervisor.update(agent.id, {"last_seen": now})
                except Exception:
                    pass
                break
        return {"server_ts": now}

    async def _unit_release(self, data, src, principal=None):
        work_id = (principal.id if principal is not None and principal.is_unit
                   else str(data.get("work_id") or src))
        unit = self.registry.release(work_id, reason=str(data.get("reason") or "released"))
        # The token dies with the unit even if it was already not registered.
        self.rpc_auth.revoke(work_id)
        if unit is not None:
            self.transport.remove_unit(work_id)
            self.leases.release_holder(work_id, reason="unit_released")
            dead = self._mark_agent_dead(work_id, reason="unit_released")
            if dead is not None:
                # The process exited without a terminal agent.finish (killed,
                # cancelled, paused, or the finish RPC was lost): hand its task
                # back to todo so a replacement worker can claim it.  Normal
                # done/blocked/failed finishes are terminal and skipped here.
                self._release_task_for_agent(
                    dead,
                    doing_reason="retry: previous agent stopped before finishing",
                    review_reason="retry: reviewer stopped before finishing")
            self._delay_release(work_id)
        return {"released": unit is not None}

    async def _unit_list(self, data, src):
        units = self.registry.list(
            kind=data.get("kind"),
            project_id=data.get("project_id"),
            status=data.get("status"),
        )
        return {"units": [u.to_dict() for u in units]}

    async def _unit_kill(self, data, src):
        work_id = str(data.get("work_id") or "")
        if not work_id:
            raise BadRequest("work_id required")
        agent = self._agent_for_unit(work_id)
        if agent is not None:
            ok = await self.supervisor.kill(agent.id, reason=str(data.get("reason") or "killed"))
            return {"accepted": ok}
        try:
            await self.transport.call(work_id, "unit.kill",
                                      {"reason": data.get("reason") or "killed"}, timeout=3.0)
            return {"accepted": True}
        except Exception:
            self.registry.mark_quarantined(work_id, "kill requested, unit unreachable")
            return {"accepted": False, "detail": "unit unreachable; marked quarantined"}

    def _delay_release(self, work_id: str) -> None:
        async def release_later() -> None:
            await asyncio.sleep(3.0)
            try:
                self.allocator.release(work_id)
            except Exception:
                self.log.debug("delayed allocator release failed for %s", work_id)

        task = asyncio.create_task(release_later())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _agent_for_unit(self, work_id: str):
        for agent in self.supervisor.list():
            if agent.unit_id == work_id:
                return agent
        return None

    def _mark_agent_dead(self, work_id: str, *, reason: str) -> Any:
        """Mark the roster row behind ``work_id`` dead; return it (or None)."""
        agent = self._agent_for_unit(work_id)
        if agent is None or agent.status in TERMINAL_AGENT_STATUSES:
            return None
        try:
            self.supervisor.update(agent.id, {"status": "dead", "error": reason})
            return agent
        except Exception:
            self.log.debug("could not mark agent dead", exc_info=True)
            return None

    def _release_task_for_agent(self, agent: Any, *, doing_reason: str,
                                review_reason: str) -> bool:
        """Return an agent's unfinished task (``doing``/``review``) to ``todo``.

        Used when a worker is killed, cancelled, lost, or found stale at boot:
        otherwise the task stays ``doing``/``review`` with a dead owner and no
        replacement worker can ever claim it.  The store clears ``assignee`` and
        timestamps on the transition to ``todo``; ``error`` keeps the retry
        reason for the next worker/lead.  A task owned by someone else is never
        touched.
        """
        task_id = getattr(agent, "task_id", None)
        if not task_id:
            return False
        try:
            task = self.projects.task_get(str(task_id))
        except SfoError:
            return False
        try:
            project = self.projects.get(task.project_id)
        except SfoError:
            return False
        if project.status in ("archived", "done"):
            # Never mutate tasks of a closed project during cleanup.
            return False
        if task.status not in ("doing", "review"):
            return False
        assignee = task.assignee
        if assignee and str(assignee) != str(getattr(agent, "id", "")):
            return False
        reason = doing_reason if task.status == "doing" else review_reason
        try:
            self.projects.task_update(task.id, {"status": "todo",
                                               "error": reason})
            return True
        except SfoError:
            self.log.warning("could not release task %s held by %s",
                             task.id, getattr(agent, "id", "?"), exc_info=True)
            return False

    def _reconcile_stale_agents(self) -> list[Any]:
        """Reclaim roster rows left behind by the previous hub process.

        A fresh hub owns the lock, so no old worker is alive; rows still
        claiming spawning/idle/working/waiting are marked dead, their tasks are
        handed back to todo, and a stale lead marks its project degraded (the
        next lead registration clears it).  Historical terminal rows and queued
        spawns are left untouched.
        """
        supervisor = getattr(self, "supervisor", None)
        reconcile = getattr(supervisor, "reconcile_stale", None)
        if supervisor is None or not callable(reconcile):
            return []
        try:
            stale = reconcile()
        except Exception:
            self.log.exception("stale roster reconciliation failed")
            return []
        for agent in stale:
            self._release_task_for_agent(
                agent,
                doing_reason=("retry: previous hub process ended before the "
                              "agent finished"),
                review_reason=("retry: previous hub process ended before the "
                               "review finished"))
            if agent.role == "lead" and agent.project_id:
                try:
                    project = self.projects.get(agent.project_id)
                    if project.degraded or project.status in ("archived",
                                                              "done"):
                        continue
                    self.projects.update(agent.project_id, {"degraded": True})
                    self.eventlog.append("project.degraded", {
                        "project_id": agent.project_id,
                        "reason": "stale lead roster entry reconciled at boot",
                    }, source="sys", project_id=agent.project_id)
                except Exception:
                    self.log.debug("could not mark project %s degraded",
                                   agent.project_id, exc_info=True)
        if stale:
            self.log.info("reconciled %d stale agent row(s) from previous hub",
                          len(stale))
        return stale

    # ------------------------------------------------------------------
    # leases
    # ------------------------------------------------------------------
    async def _lease_acquire(self, data, src, principal=None):
        from .l2.leases import validate_resource_scope

        if not data.get("resource"):
            raise BadRequest("resource required")
        holder = (principal.id if principal is not None and principal.is_unit
                  else str(data.get("holder") or src))
        # A unit may only lease a resource that names its own project; the
        # operator (and the in-process path) keeps the global namespace.
        resource = validate_resource_scope(
            str(data["resource"]),
            principal.project_id if principal is not None and principal.is_unit else None,
            principal is None or principal.is_operator,
        )
        lease = self.leases.acquire(
            resource,
            holder,
            int(data.get("ttl_s") or 300),
            renewable=bool(data.get("renewable", True)),
            preemptible=bool(data.get("preemptible", False)),
            priority=int(data.get("priority") or 0),
            metadata=dict(data.get("metadata") or {}),
        )
        return lease.to_dict()

    async def _lease_renew(self, data, src, principal=None):
        holder = (principal.id if principal is not None and principal.is_unit
                  else str(data.get("holder") or src))
        token = data.get("token")
        lease = self.leases.renew(
            str(data.get("lease_id") or ""), holder,
            int(data["ttl_s"]) if data.get("ttl_s") else None,
            token=int(token) if token is not None else None)
        return lease.to_dict()

    async def _lease_release(self, data, src, principal=None):
        holder = (principal.id if principal is not None and principal.is_unit
                  else (data.get("holder") or src))
        token = data.get("token")
        lease = self.leases.release(
            str(data.get("lease_id") or ""), holder=holder,
            reason=str(data.get("reason") or "released"),
            token=int(token) if token is not None else None)
        return lease.to_dict()

    async def _lease_list(self, data, src, principal=None):
        holder = data.get("holder")
        if principal is not None and principal.is_unit:
            # A unit sees only the leases it holds; asking for another holder
            # is treated as an attempt to enumerate someone else's state.
            if holder is not None and str(holder) != principal.id:
                raise Denied(f"{principal.id} may not list leases of {holder!r}")
            holder = principal.id
        leases = self.leases.list(holder=holder,
                                   resource=data.get("resource"),
                                   active_only=bool(data.get("active_only", True)))
        return {"leases": [lease.to_dict() for lease in leases]}

    # ------------------------------------------------------------------
    # approvals / rules
    # ------------------------------------------------------------------
    async def _approval_request(self, data, src):
        request = self.approvals.request(
            principal=str(data.get("principal") or src),
            capability=str(data.get("capability") or ""),
            scope=dict(data.get("scope") or {}),
            reason=str(data.get("reason") or ""),
            # ``preview`` stays the already-truncated display text; the full
            # redacted preview is bounded by the broker, not by the UI cap
            # (M7).
            preview=str(data.get("preview") or "")[: self.config.security.max_preview_chars],
            preview_full=str(data.get("preview_full") or ""),
            project_id=data.get("project_id"),
            task_id=data.get("task_id"),
            ttl_s=int(data["ttl_s"]) if data.get("ttl_s") else None,
        )
        return request.to_dict()

    async def _approval_status(self, data, src, principal=None):
        request = self.approvals.poll(
            str(data.get("request_id") or ""),
            principal=self._owner_principal(principal))
        # Polled every 0.5s while waiting: never ship the stored full preview.
        return request.to_public_dict()

    async def _approval_use(self, data, src, principal=None):
        ok = self.approvals.use(
            str(data.get("grant_id") or ""),
            principal=self._owner_principal(principal))
        return {"ok": ok}

    async def _approval_claim(self, data, src, principal=None):
        # M10: only the request owner (or an operator) may claim the single
        # execution slot; the broker re-checks state/grant under its lock.
        claim_id = self.approvals.claim(
            str(data.get("request_id") or data.get("id") or ""),
            principal=self._owner_principal(principal))
        return {"claim_id": claim_id}

    async def _approval_list(self, data, src):
        items = self.approvals.list(status=data.get("status"),
                                     project_id=data.get("project_id"),
                                     limit=int(data.get("limit") or 200))
        return {"approvals": [a.to_public_dict() for a in items]}

    async def _approval_decide(self, data, src):
        request = self.approvals.decide(
            str(data.get("request_id") or data.get("id") or ""),
            decision=str(data.get("decision") or ""),
            mode=str(data.get("mode") or "once"),
            by=str(data.get("by") or "operator"),
            note=str(data.get("note") or ""),
        )
        return request.to_dict()

    async def _rule_list(self, data, src):
        rules = self.policy.list_rules(active_only=bool(data.get("active_only")))
        return {"rules": [r.to_dict() for r in rules]}

    async def _rule_create(self, data, src):
        rule = self.policy.add_rule(
            effect=str(data.get("effect") or "allow"),
            capability=str(data.get("capability") or ""),
            principal=str(data.get("principal") or "*"),
            scope=dict(data.get("scope") or {}),
            risk_max=str(data.get("risk_max") or "high"),
            expires_at=data.get("expires_at"),
            uses_left=data.get("uses_left"),
            note=str(data.get("note") or ""),
            created_by=str(data.get("created_by") or "operator"),
        )
        if rule.effect == "allow":
            self.approvals.resolve_pending()
        return rule.to_dict()

    async def _rule_update(self, data, src):
        rule = self.policy.update_rule(str(data.get("rule_id") or data.get("id") or ""),
                                       dict(data.get("patch") or {}))
        self.approvals.resolve_pending()
        return rule.to_dict()

    async def _rule_delete(self, data, src):
        return {"deleted": self.policy.delete_rule(str(data.get("rule_id") or data.get("id") or ""))}

    # ------------------------------------------------------------------
    # projects / tasks
    # ------------------------------------------------------------------
    async def _project_create(self, data, src):
        name = str(data.get("name") or "").strip()
        goal = str(data.get("goal") or "").strip()
        if not name:
            raise BadRequest("project name required")
        card = await self.create_project(
            name=name, goal=goal or name,
            created_by=str(data.get("created_by") or src),
            spawn_lead=bool(data.get("spawn_lead", True)),
        )
        return card

    async def _project_list(self, data, src):
        cards = [self.project_card(p.id) for p in self.projects.list(status=data.get("status"))]
        return {"projects": cards}

    async def _project_get(self, data, src):
        return self.project_card(str(data.get("project_id") or ""))

    async def _project_update(self, data, src):
        project = self.projects.update(str(data.get("project_id") or ""),
                                       dict(data.get("patch") or {}))
        return self.project_card(project.id)

    async def _project_archive(self, data, src):
        return await self.archive_project(str(data.get("project_id") or ""),
                                          by=str(data.get("by") or src))

    async def _project_delete(self, data, src):
        return await self.delete_project(
            str(data.get("project_id") or ""),
            purge_workspace=bool(data.get("purge_workspace", True)),
            confirm=data.get("confirm"),
            by=str(data.get("by") or src),
        )

    async def _task_create(self, data, src):
        task = self.projects.add_task(
            str(data.get("project_id") or ""),
            str(data.get("title") or ""),
            str(data.get("description") or ""),
            role=data.get("role"),
            priority=int(data.get("priority") or 0),
            deps=list(data.get("deps") or []),
            created_by=str(data.get("created_by") or src),
            milestone_id=data.get("milestone_id"),
        )
        return task.to_dict()

    async def _task_list(self, data, src):
        tasks = self.projects.task_list(
            project_id=data.get("project_id"),
            status=data.get("status"),
            assignee=data.get("assignee"),
        )
        return {"tasks": [t.to_dict() for t in tasks]}

    async def _task_get(self, data, src):
        return self.projects.task_get(str(data.get("task_id") or "")).to_dict()

    async def _task_claim(self, data, src):
        task = self.projects.task_claim(str(data.get("task_id") or ""),
                                        str(data.get("agent_id") or src))
        return task.to_dict()

    async def _task_update(self, data, src):
        task = self.projects.task_update(str(data.get("task_id") or ""),
                                         dict(data.get("patch") or {}))
        return task.to_dict()

    async def _task_artifact(self, data, src):
        task = self.projects.task_artifact(str(data.get("task_id") or ""),
                                           dict(data.get("artifact") or {}))
        return task.to_dict()

    async def _task_note(self, data, src):
        task = self.projects.task_add_note(str(data.get("task_id") or ""),
                                           str(data.get("text") or ""),
                                           author=str(data.get("author") or src))
        return task.to_dict()

    async def _task_check(self, data, src):
        task = self.projects.task_check(
            str(data.get("task_id") or ""),
            item_id=data.get("item_id"),
            text=data.get("text"),
            done=bool(data.get("done", True)),
            note=str(data.get("note") or ""),
        )
        return task.to_dict()

    # ------------------------------------------------------------------
    # agents
    # ------------------------------------------------------------------
    async def _agent_register(self, data, src):
        role = str(data.get("role") or "")
        unit_id = str(data.get("unit_id") or src)
        # The supervisor pre-creates the agent when it spawns the process;
        # the worker's registration binds that record to its live unit.  Only a
        # non-terminal row may be bound: a recycled unit id must not revive a
        # dead historical agent (that would inherit its stale status/identity).
        agent = None
        for existing in self.supervisor.list():
            if (existing.unit_id == unit_id and existing.role == role
                    and existing.status not in TERMINAL_AGENT_STATUSES):
                patch = {"status": "idle", "error": None,
                         "error_code": None, "summary": ""}
                if data.get("project_id"):
                    patch["project_id"] = data["project_id"]
                if data.get("task_id"):
                    patch["task_id"] = data["task_id"]
                if data.get("model"):
                    patch["model"] = data["model"]
                agent = self.supervisor.update(existing.id, patch)
                # A unit's token remembers which agent (and task) it belongs
                # to, so later approval requests are keyed by the agent and
                # plain workers are scope-limited to that task. Attach flows
                # only learn both here.
                self.rpc_auth.bind_agent(unit_id, agent.id, agent.task_id)
                break
        if agent is None:
            agent = self.supervisor.register(
                role=role,
                project_id=data.get("project_id"),
                unit_id=unit_id,
                task_id=data.get("task_id"),
                model=str(data.get("model") or ""),
            )
            self.rpc_auth.bind_agent(unit_id, agent.id, agent.task_id)
        if role == "lead" and agent.project_id:
            # A lead just came back (fresh spawn or attach): clear the degraded
            # flag set when the previous lead went offline.  This runs on both
            # paths; the old code only reached it when no roster row matched,
            # so an operator re-spawn never cleared degraded.
            try:
                project = self.projects.get(agent.project_id)
                if project.degraded:
                    self.projects.update(agent.project_id, {"degraded": False})
            except Exception:
                self.log.debug("could not clear degraded for %s",
                               agent.project_id, exc_info=True)
        return agent.to_dict()

    async def _agent_update(self, data, src):
        agent = self.supervisor.update(str(data.get("agent_id") or ""),
                                       dict(data.get("patch") or {}))
        return agent.to_dict()

    async def _agent_finish(self, data, src):
        agent = self.supervisor.finish(
            str(data.get("agent_id") or ""),
            str(data.get("summary") or ""),
            status=str(data.get("status") or "done"),
            error=(str(data["error"]) if data.get("error") is not None else None),
            error_code=(str(data["error_code"])
                        if data.get("error_code") is not None else None),
        )
        return agent.to_dict()

    async def _agent_spawn(self, data, src):
        # Route every spawn (operator RPC, assistant tool, web) through the
        # same scope/workspace guard so an unbound agent cannot be created.
        return await self.spawn_agent(
            str(data.get("role") or ""),
            data.get("project_id"),
            data.get("task_id"),
        )

    async def _agent_kill(self, data, src):
        agent_id = str(data.get("agent_id") or "")
        try:
            agent = self.supervisor.get(agent_id)
        except Exception:
            agent = None
        ok = await self.supervisor.kill(agent_id,
                                        reason=str(data.get("reason") or "killed"))
        if agent is not None:
            self._cancel_agent_approvals(agent, "agent killed")
            if ok:
                self._release_task_for_agent(
                    agent,
                    doing_reason="retry: agent killed",
                    review_reason="retry: reviewer killed")
        return {"ok": ok}

    async def _agent_list(self, data, src):
        agents = self.supervisor.list(project_id=data.get("project_id"),
                                      status=data.get("status"))
        return {"agents": [a.to_dict() for a in agents]}

    # ------------------------------------------------------------------
    # events / memory / chat
    # ------------------------------------------------------------------
    def _validate_event_append(self, data: dict) -> dict:
        """Apply the X2 event-trust policy to one external ``event.append``.

        Identity/project/source have already been bound by M5; this layer
        decides *which* types external callers may report and how large the
        payload may be.  Audit/system events stay hub-only.
        """
        event_type = data.get("type")
        if not isinstance(event_type, str) or not event_type.strip():
            raise BadRequest("event type required")
        event_type = event_type.strip()
        if event_type not in ALLOWED_RPC_EVENT_TYPES:
            raise Denied(
                f"event type {event_type!r} may not be appended over rpc")
        payload = data.get("data")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise BadRequest("event data must be an object")
        try:
            encoded = json.dumps(payload, ensure_ascii=False, default=str,
                                 separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise BadRequest(
                f"event data is not JSON-serializable: {exc}") from exc
        if len(encoded) > RPC_EVENT_DATA_MAX_BYTES:
            raise BadRequest(
                f"event data too large: {len(encoded)} bytes "
                f"(limit {RPC_EVENT_DATA_MAX_BYTES})")
        data["type"] = event_type
        data["data"] = payload
        return data

    def _on_unit_offline(self, payload: dict) -> None:
        data = payload.get("data") if isinstance(payload, dict) else {}
        work_id = (data or {}).get("work_id")
        if not work_id:
            return
        self.rpc_auth.revoke(work_id)
        self.transport.remove_unit(work_id)
        self.leases.release_holder(work_id, reason="unit_offline")
        agent = self._agent_for_unit(work_id)
        if agent is None:
            return
        self.supervisor.update(agent.id, {
            "status": "dead",
            "error": "unit offline",
        })
        self._cancel_agent_approvals(agent, "agent offline")
        if agent.role == "lead" and agent.project_id:
            try:
                self.projects.update(agent.project_id, {"degraded": True})
                self.eventlog.append("project.degraded", {
                    "project_id": agent.project_id,
                    "reason": "lead unit offline",
                }, source="sys", project_id=agent.project_id)
            except Exception:
                self.log.debug("could not mark project degraded", exc_info=True)
        # Free the task so a restarted or replacement worker can pick it up.
        if agent.task_id:
            self._release_task_for_agent(
                agent,
                doing_reason="retry: previous agent went offline",
                review_reason="retry: reviewer went offline")

    async def _event_append(self, data, src, principal: Principal | None = None):
        # External units may not choose their provenance: the hub stamps
        # ``agent:<agent_id>``/``unit:<work_id>`` and the credential's project.
        # In-process callers (principal is None) keep the trusted operator path.
        source = str(data.get("source") or src)
        project_id = data.get("project_id")
        if principal is not None and principal.is_unit:
            source = (f"agent:{principal.agent_id}"
                      if principal.agent_id else f"unit:{principal.id}")
            project_id = principal.project_id
        record = self.eventlog.append(
            str(data.get("type") or ""),
            dict(data.get("data") or {}),
            source=source,
            project_id=project_id,
        )
        return {"seq": record.seq, "id": record.id}

    async def _project_health(self, data, src, principal=None):
        project_id = str(data.get("project_id") or "")
        if not project_id and principal is not None:
            project_id = str(principal.project_id or "")
        agent = None
        agent_id = getattr(principal, "agent_id", None) if principal else None
        if agent_id:
            try:
                agent = self.supervisor.get(str(agent_id))
            except SfoError:
                agent = None
        return self.project_health(project_id, agent=agent)

    async def _event_since(self, data, src):
        # ``seq`` keeps the incremental SSE-style contract; the optional
        # filters turn the same call into a replay query (by agent/source/time/
        # type).  Older clients that only send ``seq`` are unchanged.
        # ``latest`` (set by the event.query tool when there is no usable
        # cursor or time bound) returns the newest N records instead of the
        # oldest N from ``since(0)``.
        filters = any(data.get(key) not in (None, "")
                      for key in ("source", "agent_id", "since_ts", "until_ts",
                                  "types"))
        limit = int(data.get("limit") or 500)
        raw_latest = data.get("latest")
        latest = (raw_latest is True
                  or str(raw_latest).strip().lower() in ("1", "true", "yes"))
        try:
            seq = int(data.get("seq") or 0)
        except (TypeError, ValueError):
            raise BadRequest("seq must be an integer") from None
        if filters:
            types = data.get("types")
            if isinstance(types, str):
                types = [item.strip() for item in types.split(",") if item.strip()]
            records = self.eventlog.query(
                project_id=data.get("project_id"),
                types=types,
                source=data.get("source") or None,
                agent_id=data.get("agent_id") or None,
                since_ts=data.get("since_ts"),
                until_ts=data.get("until_ts"),
                limit=limit,
            )
        elif latest and seq <= 0:
            # Newest N matching records, returned oldest-first by EventLog.
            records = self.eventlog.query(
                project_id=data.get("project_id"), limit=limit)
        else:
            records = self.eventlog.since(
                seq,
                limit=limit,
                project_id=data.get("project_id"),
            )
        return {"events": [r.to_dict() for r in records]}

    async def _memory_get(self, data, src):
        return {"value": self.memory.get(str(data.get("project_id") or ""),
                                         str(data.get("key") or ""))}

    async def _memory_list(self, data, src):
        project_id = str(data.get("project_id") or "")
        return {"memory": self.memory.all(project_id)}

    async def _memory_set(self, data, src):
        value = self.memory.set(str(data.get("project_id") or ""),
                                str(data.get("key") or ""),
                                data.get("value"))
        self.eventlog.append("memory.updated", {
            "project_id": data.get("project_id"),
            "key": data.get("key"),
        }, source=str(src), project_id=data.get("project_id"))
        return {"value": value}

    async def _chat_send(self, data, src):
        message = await self.chat.send_user(str(data.get("text") or ""),
                                            from_=str(data.get("from") or "human:operator"))
        return message

    # ------------------------------------------------------------------
    # high-level operations used by the web layer and the chat assistant
    # ------------------------------------------------------------------
    async def create_project(self, name: str, goal: str, *, created_by: str = "human:operator",
                             spawn_lead: bool = True) -> dict:
        plan = plan_for(goal, title=name)
        milestone_titles: list[str] = []
        for item in plan:
            if item.milestone and item.milestone not in milestone_titles:
                milestone_titles.append(item.milestone)
        project = self.projects.create(
            name, goal, created_by=created_by,
            milestones=[{"title": title} for title in milestone_titles],
        )
        # The house must be readable before the work starts: nameplate,
        # fixed layout, seed task and memory are written before planner tasks.
        self._onboard_project(project, write_files=True, seed_task=True)
        title_to_milestone = {m.title: m.id for m in project.milestones}
        for item in plan:
            self.projects.add_task(
                project.id, item.title, item.description,
                role=item.role, priority=item.priority,
                created_by=created_by,
                milestone_id=title_to_milestone.get(item.milestone or ""),
            )
        self.projects.update(project.id, {"status": "active"})
        if spawn_lead:
            try:
                await self.supervisor.spawn("lead", project.id, reason="project_created")
            except SfoError as exc:
                self.log.warning("could not spawn lead for %s: %s", project.id, exc.message)
                self.eventlog.append("agent.failed", {
                    "role": "lead", "project_id": project.id,
                    "error": exc.message,
                }, source="sys", project_id=project.id)
        return self.project_card(project.id)

    async def attach_project(self, name: str, path: str, *, goal: str = "",
                             allow_writes: bool = False,
                             created_by: str = "human:operator") -> dict:
        """Attach an existing local directory as a project.

        The directory is never created, copied or deleted by the system. Agents
        are read-only unless ``allow_writes`` is explicitly true; even then
        they must still pass normal capability approvals.
        """
        target = self._validate_attach_path(path)
        for existing in self.projects.list():
            try:
                same = Path(existing.workspace).resolve() == target
            except (OSError, RuntimeError):
                same = False
            if same and existing.status != "archived":
                card = self.project_card(existing.id)
                card["attached_now"] = False
                card["existing"] = True
                return card
        mode = "attached-rw" if allow_writes else "attached-ro"
        project = self.projects.create(
            name or target.name, goal, created_by=created_by,
            workspace=target, workspace_mode=mode)
        # Never mutate an attached tree implicitly: inspect it, seed the
        # board/memory (state only), and let project.health report missing
        # layout with a fix.  An attached-rw project opts in explicitly.
        onboard = self._onboard_project(project, write_files=False,
                                        seed_task=True)
        self.eventlog.append("project.attach.completed", {
            "project_id": project.id,
            "name": project.name,
            "path": project.workspace,
            "workspace_mode": mode,
            "by": created_by,
            "onboarded": onboard,
        }, source="operator", project_id=project.id)
        card = self.project_card(project.id)
        card["attached_now"] = True
        card["existing"] = False
        return card

    def _seed_project_memory(self, project: Any) -> list[str]:
        """Write onboarding memory keys that do not exist yet (never overwrite)."""
        seed = project_onboarding.memory_seed(project)
        seeded: list[str] = []
        for key, value in seed.items():
            try:
                if self.memory.get(project.id, key) is None:
                    self.memory.set(project.id, key, value)
                    seeded.append(key)
            except SfoError:
                self.log.warning("could not seed memory %s/%s", project.id, key,
                                 exc_info=True)
        return seeded

    def _onboard_project(self, project: Any, *, write_files: bool,
                         seed_task: bool = True) -> dict:
        """Apply the onboarding kit to one project and record what changed.

        Filesystem scaffolding is best effort: a read-only or permission-denied
        workspace must not fail project creation.  The health check exposes the
        missing pieces with a fix, which is the whole point of the kit.
        """
        scaffold = project_onboarding.ensure_scaffold(project, write=write_files)
        seeded = self._seed_project_memory(project)
        seed_task_id: str | None = None
        try:
            existing = self.projects.task_list(project_id=project.id)
        except SfoError:
            existing = []
        if seed_task and not project_onboarding.seed_task_present(existing):
            spec = project_onboarding.seed_task_spec(project)
            try:
                task = self.projects.add_task(
                    project.id, spec["title"], spec["description"],
                    role=spec["role"], priority=spec["priority"],
                    created_by=spec["created_by"])
                seed_task_id = task.id
            except SfoError:
                self.log.warning("could not seed task for %s", project.id,
                                 exc_info=True)
        payload = {
            "project_id": project.id,
            "workspace": str(project.workspace),
            "write_files": bool(write_files),
            "scaffold": scaffold,
            "memory_keys": seeded,
            "seed_task_id": seed_task_id,
        }
        try:
            self.eventlog.append("project.onboarded", payload, source="sys",
                                 project_id=project.id)
        except Exception:  # pragma: no cover - telemetry is best effort
            self.log.debug("project.onboarded append failed", exc_info=True)
        return payload

    async def onboard_project(self, project_id: str, *,
                              by: str = "human:operator") -> dict:
        """Idempotently (re)apply scaffold, seed task and memory to a project."""
        project = self.projects.get(project_id)
        self.eventlog.append("project.onboard.requested", {
            "project_id": project_id, "by": by,
        }, source="operator", project_id=project_id)
        result = self._onboard_project(project, write_files=True,
                                       seed_task=True)
        result["health"] = self.project_health(project_id)
        return result

    def project_health(self, project_id: str, *, agent: Any = None) -> dict:
        """Return the project health report (see ``projects.health``)."""
        project = self.projects.get(project_id)
        tasks = self.projects.task_list(project_id=project_id)
        agents = self.supervisor.list(project_id=project_id)
        return build_project_health(
            project, tasks, memory=self.memory, policy=self.policy,
            agents=agents, agent=agent, security=self.config.security,
            paths=self.paths, eventlog=self.eventlog)

    async def set_project_access(self, project_id: str, *, allow_writes: bool,
                                 by: str = "human:operator") -> dict:
        mode = "attached-rw" if allow_writes else "attached-ro"
        project = self.projects.set_workspace_mode(project_id, mode)
        self.eventlog.append("project.access.changed", {
            "project_id": project.id,
            "workspace_mode": mode,
            "by": by,
        }, source="operator", project_id=project.id)
        return self.project_card(project.id)

    def _resolve_project_workspace(self, project_id: str) -> str:
        """Trusted project workspace lookup for policy/approval risk scopes.

        Managed projects resolve under ``projects_root``; attached projects
        resolve to the operator-chosen directory.  Unknown ids raise
        :class:`NotFound`; the policy engine then falls back to the managed
        path (which does not exist), keeping the request fail-closed.
        """
        return self.projects.get(str(project_id)).workspace

    def _validate_attach_path(self, path: str) -> Path:
        raw = str(path or "").strip()
        if not raw:
            raise BadRequest("path required")
        target = Path(raw).expanduser()
        try:
            target = target.resolve()
        except (OSError, RuntimeError) as exc:
            raise BadRequest(f"invalid path: {exc}") from exc
        if not target.exists():
            raise ValidationError(f"目录不存在：{target}")
        if not target.is_dir():
            raise ValidationError(f"不是目录：{target}")
        if target == Path(target.anchor):
            raise ValidationError("refusing to attach the filesystem root")
        state = self.paths.state_dir.resolve()
        if target == state or state in target.parents:
            raise ValidationError("refusing to attach the StackFlowOS state directory")
        denied = ("/etc", "/root", "/proc", "/sys", "/dev", "/boot",
                  "/bin", "/sbin", "/lib", "/lib64", "/usr")
        for prefix in denied:
            denied_path = Path(prefix)
            if target == denied_path or denied_path in target.parents:
                raise ValidationError(f"refusing to attach system directory: {prefix}")
        return target

    async def archive_project(self, project_id: str, *, by: str = "human:operator") -> dict:
        project = self.projects.get(project_id)
        killed = await self.supervisor.kill_project(project.id, reason="project_archived")
        stopped = await self._wait_agents_stopped(project.id, timeout=5.0)
        await notify_project_closed(self.extensions, project.id,
                                    "project_archived")
        canceled = self._cancel_project_approvals(project.id, "project archived")
        leases = self._release_project_leases(project.id)
        project = self.projects.archive(project.id)
        self.eventlog.append("project.archive.completed", {
            "project_id": project.id,
            "by": by,
            "agents_stopped": killed,
            "agents_stopped_cleanly": stopped,
            "approvals_canceled": canceled,
            "leases_released": leases,
        }, source="operator", project_id=project.id)
        return {
            "project": self.project_card(project.id),
            "agents_stopped": killed,
            "agents_stopped_cleanly": stopped,
            "approvals_canceled": canceled,
            "leases_released": leases,
        }

    async def delete_project(self, project_id: str, *, purge_workspace: bool = True,
                             confirm: str | None = None,
                             by: str = "human:operator") -> dict:
        """Permanently remove a project after stopping its agents.

        This is the destructive path: callers must pass ``confirm`` equal to
        the project name (or id). The event log keeps the deletion record; the
        project JSON record, its tasks and (optionally) the workspace are gone.
        """
        project = self.projects.get(project_id)
        expected = {project.name, project.id}
        if confirm is None or str(confirm).strip() not in expected:
            raise BadRequest(
                "project deletion requires confirm=<project name>",
                detail={"project_id": project_id, "name": project.name})
        task_count = len(self.projects.task_list(project_id=project_id))
        killed = await self.supervisor.kill_project(project_id, reason="project_deleted")
        stopped = await self._wait_agents_stopped(project_id, timeout=8.0)
        # Stop project-scoped extension resources (pi RPC) before the record
        # and workspace disappear.
        await notify_project_closed(self.extensions, project_id,
                                    "project_deleted")
        canceled = self._cancel_project_approvals(project_id, "project deleted")
        leases = self._release_project_leases(project_id)
        record = self.projects.delete(project_id)
        try:
            self.memory.delete(project_id)
        except (ValidationError, OSError):
            self.log.debug("memory cleanup failed", exc_info=True)
        purged = False
        purge_error: str | None = None
        external_preserved = bool(record.external)
        if purge_workspace and external_preserved:
            purge_error = "external workspace is never deleted"
        elif purge_workspace:
            try:
                purged = self._purge_workspace(record)
            except Exception as exc:
                purge_error = str(exc)
                self.log.exception("workspace purge failed for %s", project_id)
                self.eventlog.append("project.purge.failed", {
                    "project_id": project_id, "error": purge_error,
                }, source="sys", project_id=project_id)
        self.eventlog.append("project.delete.completed", {
            "project_id": project_id,
            "name": record.name,
            "by": by,
            "tasks_removed": task_count,
            "agents_stopped": killed,
            "agents_stopped_cleanly": stopped,
            "approvals_canceled": canceled,
            "leases_released": leases,
            "workspace_purged": purged,
            "external_workspace_preserved": external_preserved,
            "purge_error": purge_error,
        }, source="operator", project_id=project_id)
        return {
            "deleted": project_id,
            "name": record.name,
            "tasks_removed": task_count,
            "agents_stopped": killed,
            "agents_stopped_cleanly": stopped,
            "approvals_canceled": canceled,
            "leases_released": leases,
            "workspace_purged": purged,
            "external_workspace_preserved": external_preserved,
            "purge_error": purge_error,
        }

    async def _wait_agents_stopped(self, project_id: str, *,
                                   timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        terminal = ("done", "blocked", "failed", "dead")
        while time.monotonic() < deadline:
            active_agents = [agent for agent in self.supervisor.list(project_id=project_id)
                             if agent.status not in terminal]
            # supervisor.kill marks the roster dead before the OS process
            # actually exits; also wait for the unit to release its address.
            active_units = [unit for unit in self.registry.list(project_id=project_id)
                            if unit.status in ("online", "suspect")]
            if not active_agents and not active_units:
                return True
            await asyncio.sleep(0.2)
        return False

    def _cancel_orphan_approvals(self) -> int:
        """On boot, deny pending approvals whose principal agent is gone."""
        canceled = 0
        for request in self.approvals.list(status="pending"):
            principal = request.principal
            if not principal.startswith("agent-"):
                continue
            try:
                agent = self.supervisor.get(principal)
            except Exception:
                agent = None
            if agent is not None and agent.status not in ("dead", "blocked", "failed", "done"):
                continue
            try:
                self.approvals.decide(request.id, decision="deny", by="system",
                                      note="orphaned: agent is not active")
                canceled += 1
            except Exception:
                self.log.debug("could not cancel orphan approval %s", request.id,
                               exc_info=True)
        if canceled:
            self.log.info("canceled %d orphaned approval(s) on boot", canceled)
        return canceled

    def _cancel_agent_approvals(self, agent, reason: str) -> int:
        """Deny approvals left behind by a dead agent so they stop hanging."""
        canceled = 0
        principals = {agent.id, agent.unit_id}
        for request in self.approvals.list(status="pending"):
            if request.principal not in principals:
                continue
            try:
                self.approvals.decide(request.id, decision="deny", by="system",
                                      note=reason)
                canceled += 1
            except Exception:
                self.log.debug("could not cancel approval %s", request.id,
                               exc_info=True)
        return canceled

    def _cancel_project_approvals(self, project_id: str, reason: str) -> int:
        canceled = 0
        for request in self.approvals.list(status="pending", project_id=project_id):
            try:
                self.approvals.decide(request.id, decision="deny", by="system",
                                      note=reason)
                canceled += 1
            except Exception:
                self.log.debug("could not cancel approval %s", request.id,
                               exc_info=True)
        return canceled

    def _release_project_leases(self, project_id: str) -> int:
        released = 0
        prefix = f"project:{project_id}:"
        for lease in list(self.leases.list(active_only=True)):
            if not (lease.resource.startswith(prefix)
                    or (lease.metadata or {}).get("project_id") == project_id):
                continue
            try:
                self.leases.release(lease.id, holder=lease.holder,
                                    reason="project_closed")
                released += 1
            except Exception:
                self.log.debug("could not release lease %s", lease.id,
                               exc_info=True)
        for agent in self.supervisor.list(project_id=project_id):
            for holder in (agent.id, agent.unit_id):
                if not holder:
                    continue
                try:
                    released += len(self.leases.release_holder(
                        holder, reason="project_closed"))
                except Exception:
                    self.log.debug("could not release leases for %s", holder,
                                   exc_info=True)
        return released

    def _purge_workspace(self, project) -> bool:
        """Remove ``<projects_dir>/<project_id>`` after a containment check."""
        if getattr(project, "external", False):
            raise ValidationError("refusing to purge an attached external workspace")
        projects_root = self.paths.projects_dir.resolve()
        # M9: validate the record's id (it may come from old/hostile state)
        # before joining it into the projects root, then keep the explicit
        # containment check on the directory we are about to delete.
        project_dir = project_workspace(projects_root, project.id).parent
        if project_dir == projects_root or project_dir.parent != projects_root:
            raise ValidationError(
                "refusing to purge outside the projects directory",
                detail={"path": str(project_dir), "root": str(projects_root)})
        if project_dir.name != project.id:
            raise ValidationError("refusing to purge an unexpected path")
        if not project_dir.exists():
            return False
        shutil.rmtree(project_dir)
        return True

    def _start_maintenance_loop(self) -> None:
        """Expire approvals and leases even when nobody is polling them."""
        async def loop() -> None:
            while not self._stopped:
                await asyncio.sleep(1.0)
                if self._stopped:
                    return
                try:
                    expired = self.approvals.sweep()
                    if expired:
                        self.log.info("%d approval(s) expired", len(expired))
                except Exception:
                    self.log.exception("approval sweep failed")
                try:
                    self.leases.sweep()
                except Exception:
                    self.log.exception("lease sweep failed")

        self._maintenance_task = asyncio.create_task(loop(), name="maintenance-loop")


    async def complete_project(self, project_id: str, *, by: str = "human:operator") -> dict:
        project = self.projects.get(project_id)
        if project.status not in ("review", "active"):
            raise Conflict(f"project {project_id} is {project.status}")
        for task in self.projects.task_list(project_id=project_id):
            if task.status in ("review",):
                self.projects.task_update(task.id, {"status": "done"})
        self.projects.update(project_id, {"status": "done"})
        await self.supervisor.kill_project(project_id, reason="project_done")
        await notify_project_closed(self.extensions, project_id,
                                    "project_completed")
        self.eventlog.append("project.completed", {"project_id": project_id, "by": by},
                             source="operator", project_id=project_id)
        return self.project_card(project_id)

    async def decide_approval(self, request_id: str, *, decision: str, mode: str = "once",
                              note: str = "", by: str = "human:operator") -> dict:
        request = self.approvals.decide(request_id, decision=decision, mode=mode,
                                        by=by, note=note)
        self.eventlog.append("approval.ui_decided", {
            "request_id": request.id, "decision": decision, "mode": mode,
            "by": by,
        }, source="operator", project_id=request.project_id)
        return request.to_dict()

    async def spawn_agent(self, role: str, project_id: str | None = None,
                          task_id: str | None = None) -> dict:
        """Spawn a worker with an explicit, ready project scope.

        An agent without a project can do nothing useful: every tool is either
        scoped away or escalates to high risk, and the process burns its step
        budget before ending as a mystery failure.  Refuse the spawn instead
        and name the missing precondition.
        """
        if not project_id:
            raise BadRequest(
                "派工必须绑定项目（project_id）：没有 scope 的 Agent 无法访问"
                "工作区/任务，最终只会以 blocked 结束。",
                detail={"role": role, "reason": "project scope is required"})
        project = self.projects.get(str(project_id))
        if project.status == "archived":
            raise Conflict(f"project {project_id} is archived; unarchive or "
                           "pick another project",
                           detail={"project_id": project.id,
                                   "status": project.status})
        workspace = Path(str(project.workspace or ""))
        if not workspace.is_absolute() or not workspace.is_dir():
            raise Conflict(
                f"project {project_id} has no usable workspace: {workspace}",
                detail={"project_id": project.id,
                        "workspace": str(workspace),
                        "fix": "恢复工作区或重新接入项目后重试"})
        agent = await self.supervisor.spawn(role, project.id,
                                            task_id=task_id,
                                            reason="operator_requested")
        return agent.to_dict()

    async def kill_agent(self, agent_id: str) -> bool:
        return await self.supervisor.kill(agent_id, reason="operator_requested")

    async def kill_unit(self, work_id: str) -> dict:
        if work_id == "sys.0":
            raise BadRequest("sys.0 is the hub itself; stop the hub process instead")
        if work_id in {unit.get("unit_id") for unit in self.logical_units()}:
            raise BadRequest(
                "in-process service units cannot be killed independently; "
                "restart the hub or disable the service")
        return await self._unit_kill({"work_id": work_id, "reason": "operator_requested"},
                                     "operator")

    async def update_config(self, patch: dict) -> dict:
        if not isinstance(patch, dict) or not patch:
            raise BadRequest("config patch required")
        patch = dict(patch)
        llm_patch = patch.get("llm")
        if isinstance(llm_patch, dict):
            llm_patch = dict(llm_patch)
            # The UI shows the key as "***"; echoing that back must not
            # overwrite the real secret.
            if llm_patch.get("api_key") == "***":
                llm_patch.pop("api_key")
            patch["llm"] = llm_patch
        previous_mode = self.config.transport.mode
        previous_port = self.config.web.port
        previous_provider = getattr(self.provider, "name", "")
        # Build the candidate provider before persisting so an invalid model
        # or base URL cannot leave a broken config on disk.
        candidate = self.config.with_overrides(patch)
        new_provider = make_provider(candidate.llm)
        cfg = self.config.update(patch)
        self.config = cfg
        # Apply what can be applied live.
        try:
            self.approvals.approval_ttl_s = cfg.security.approval_ttl_s
            self.approvals.grant_ttl_s = cfg.security.grant_ttl_s
            self.policy.auto_allow_low = cfg.security.auto_allow_low
            self.policy.medium_default = cfg.security.medium_default
            self.policy.high_default = cfg.security.high_default
            self.approvals.resolve_pending()
        except Exception:
            self.log.exception("live config application failed")
        # Chat sessions hold a provider instance; rebuild it so a model
        # switch takes effect on the next message instead of on hub restart.
        self.provider = new_provider
        from .ai.llm import attach_runtime

        attach_runtime(new_provider, self)
        if getattr(self, "chat", None) is not None:
            self.chat.provider = new_provider
        if getattr(self, "agent_chat", None) is not None:
            # A live model switch must reach the next agent-chat turn too.
            self.agent_chat.provider = new_provider
        # Live config fan-out: the supervisor re-reads limits/models for the
        # next worker, extensions reconcile their own state.  A subsystem that
        # cannot apply a field reports it through its own event/health entry;
        # the persisted config remains the source of truth.
        for target in (self.supervisor, self.chat, self.agent_chat):
            hook = getattr(target, "on_config", None)
            if hook is None:
                continue
            try:
                await maybe_await(hook(cfg))
            except Exception:
                self.log.exception("live config application failed for %s",
                                   getattr(target, "name", type(target).__name__))
        try:
            await notify_config(self.extensions, cfg)
        except Exception:
            self.log.exception("extension config fan-out failed")
        if getattr(new_provider, "name", "") != previous_provider:
            self.eventlog.append("sys.llm.updated", {
                "provider": getattr(new_provider, "name", ""),
                "model": getattr(new_provider, "model", ""),
            }, source="sys")
            self.log.info("llm provider switched to %s (%s)",
                          getattr(new_provider, "name", "?"),
                          getattr(new_provider, "model", ""))
        restart_required = []
        if cfg.transport.mode != previous_mode:
            restart_required.append("transport.mode")
        if cfg.web.port != previous_port:
            restart_required.append("web.port")
        self.eventlog.append("sys.config.updated", {
            "patch": redact_secrets(patch), "restart_required": restart_required,
        }, source="operator")
        return {"config": cfg.public_dict(), "restart_required": restart_required}

    async def operator_tool(self, tool: str, args: dict, *,
                            subject: str = "human:operator") -> dict:
        """Run one assistant/operator tool directly (audited, no approval queue)."""
        return await self.operator.run(tool, args, subject=subject)

    async def assistant_tool(self, tool: str, args: dict, *,
                             subject: str = "human:operator") -> dict:
        """Compatibility alias for the operator tool entry point."""
        return await self.operator_tool(tool, args, subject=subject)

    # ------------------------------------------------------------------
    # projections for the UI
    # ------------------------------------------------------------------
    def project_card(self, project_id: str) -> dict:
        card = self.projects.card(project_id)
        counts = card.get("counts") or {}
        card["total_tasks"] = sum(int(v) for v in counts.values())
        agents = [a.to_dict() for a in self.supervisor.list(project_id=project_id)
                  if a.status not in ("dead",)]
        pending = [r for r in self.approvals.list(status="pending", project_id=project_id)]
        leases = self.leases.list(active_only=True)
        card["agents"] = agents
        card["pending_approvals"] = len(pending)
        card["leases"] = [l.to_dict() for l in leases
                          if _lease_project_id(l) == project_id]
        return card

    def health(self) -> dict:
        transport_ok = bool(getattr(self.transport, "running", False))
        payload = {
            "status": "ok" if transport_ok else "degraded",
            "http": "ok",
            "transport": "ok" if transport_ok else "down",
            "version": self.version,
            "uptime_s": int(time.time() - self.started_at / 1000),
            "units": self.stats().get("units", {}),
        }
        for key, service in (("eventlog", getattr(self, "eventlog", None)),
                             ("leases", getattr(self, "leases", None))):
            hook = getattr(service, "health", None)
            if hook is None:
                continue
            try:
                payload[key] = hook()
            except Exception:  # noqa: BLE001 - health must never raise
                payload[key] = {"ok": False}
        if getattr(self, "extensions", None):
            payload["extensions"] = extension_health(self.extensions)
        return payload

    def stats(self) -> dict:
        cards = self.unit_cards()
        by_status: dict[str, int] = {}
        by_kind: dict[str, int] = {}
        by_tier: dict[str, int] = {}
        online = 0
        for card in cards:
            status = str(card.get("status") or "")
            state = str(card.get("state") or status)
            by_status[status] = by_status.get(status, 0) + 1
            by_kind[str(card.get("kind") or "")] = (
                by_kind.get(str(card.get("kind") or ""), 0) + 1)
            tier = str(card.get("tier") or "worker")
            by_tier[tier] = by_tier.get(tier, 0) + 1
            if state in ("ready", "degraded", "online", "suspect", "draining"):
                online += 1
        units = {
            "total": len(cards),
            "online": online,
            "by_status": dict(sorted(by_status.items())),
            "by_kind": dict(sorted(by_kind.items())),
            "by_tier": dict(sorted(by_tier.items())),
        }
        agents = self.supervisor.stats()
        return {
            "units": units,
            "agents": agents,
            "projects": len(self.projects.list()),
            "active_projects": len([p for p in self.projects.list()
                                    if p.status in ("active", "review", "degraded")]),
            "leases": len(self.leases.list(active_only=True)),
            "pending_approvals": self.approvals.pending_count(),
            "events": self.eventlog.last_seq,
            "uptime_s": int(time.time() - self.started_at / 1000),
        }

    def state_summary(self) -> str:
        snap = self.snapshot()
        projects = snap.get("projects") or []
        active = [p for p in projects if p.get("status") in ("active", "review", "degraded")]
        agents = [a for a in (snap.get("agents") or [])
                  if a.get("status") in ("working", "waiting", "idle")]
        approvals = snap.get("approvals") or []
        parts = [f"{len(active)} 个进行中项目", f"{len(agents)} 个在岗 Agent",
                 f"{len(approvals)} 个待审批"]
        return "，".join(parts)

    def sys_unit(self) -> dict:
        """The hub itself is a unit: sys.0 with addresses and a lifecycle."""
        now = now_ms()
        return {
            "work_id": "sys.0",
            "unit_id": "sys.0",
            "kind": "sys",
            "role": "hub",
            "tier": "system",
            "label": "hub · 系统单元",
            "project_id": None,
            "pid": os.getpid(),
            "host": self.config.system.host_label,
            "transport": self.config.transport.mode,
            "rpc_address": self.sys_addresses.rpc,
            "events_address": self.sys_addresses.events,
            "status": "online",
            "state": "ready",
            "reason": None,
            "abilities": [
                {"name": "sys.rpc", "scope": "system"},
                {"name": "sys.events", "scope": "system"},
                {"name": "web.http", "scope": "console"},
            ],
            "hwinfo": {},
            "started_at": self.started_at,
            "last_seen": now,
            "restart_count": 0,
            "metadata": {"role": "hub", "web_port": self.config.web.port,
                         "description": "hub 进程：注册表/监管/配置/HTTP/NNG 入口"},
            "runtime": {
                "mode": "sys",
                "host_unit": None,
                "host": self.config.system.host_label,
                "pid": os.getpid(),
                "module": "stackflowos.app:App",
                "started_at": self.started_at,
            },
            "endpoints": [
                {"name": "rpc", "transport": "nng-req",
                 "address": self.sys_addresses.rpc},
                {"name": "events", "transport": "nng-pub",
                 "address": self.sys_addresses.events},
                {"name": "http", "transport": "http",
                 "address": f"http://127.0.0.1:{self.config.web.port}"},
            ],
            "ref": "unit://sys.0",
            "critical": True,
            "requires": [],
            "actions": ["probe"],
            "lease": {"type": "host", "host_unit": None, "interval_s": 5,
                      "renewed_at": now},
            "provides": {},
        }

    def _logical_service(self, unit_id: str, kind: str, label: str,
                         abilities: list[str], *, tier: str = "service",
                         critical: bool = False, state: str = "ready",
                         reason: str | None = None,
                         requires: tuple[str, ...] = (),
                         provides: dict | None = None,
                         endpoints: list[dict] | None = None,
                         metadata: dict | None = None) -> dict:
        """A hub-resident service unit (no pid, no fake socket address)."""
        now = now_ms()
        status = {"ready": "online", "degraded": "degraded",
                  "disabled": "disabled", "failed": "failed",
                  "waiting": "waiting"}.get(state, "online")
        return {
            "work_id": unit_id,
            "unit_id": unit_id,
            "kind": kind,
            "role": None,
            "tier": tier,
            "label": label,
            "project_id": None,
            "pid": None,
            "host": self.config.system.host_label,
            "transport": "inproc",
            "rpc_address": None,
            "events_address": None,
            "status": status,
            "state": state,
            "reason": reason,
            "abilities": [{"name": name, "scope": "system"}
                          for name in abilities],
            "hwinfo": {},
            "started_at": self.started_at,
            "last_seen": now,
            "restart_count": 0,
            "metadata": metadata or {},
            "runtime": {
                "mode": "in_process",
                "host_unit": "sys.0",
                "host": self.config.system.host_label,
                "pid": None,
                "module": f"stackflowos.app:{unit_id}",
                "started_at": self.started_at,
            },
            "endpoints": endpoints or [
                {"name": "inproc", "transport": "inproc", "address": unit_id}],
            "ref": f"unit://{unit_id}",
            "critical": critical,
            "requires": list(requires),
            "actions": ["probe"],
            "lease": {"type": "host", "host_unit": "sys.0",
                      "interval_s": 5, "renewed_at": now},
            "provides": provides or {},
        }

    def logical_units(self) -> list[dict]:
        """The hub's real services exposed as in-process units.

        This deliberately does not invent a process/PID for them: runtime.mode
        and endpoints carry the truth, while the old flat fields stay null.
        """
        from .agents.tools import TOOLS

        units: list[dict] = []
        events_ok = os.access(self.paths.events_dir, os.W_OK)

        units.append(self._logical_service(
            "store.eventlog", "store", "事件日志",
            ["eventlog.append", "eventlog.query"], tier="system",
            critical=True,
            state="ready" if events_ok else "degraded",
            reason=None if events_ok else "events 目录不可写",
            provides={"events": self.eventlog.last_seq},
            metadata={"description": "append-only JSONL 事件流"},
        ))
        units.append(self._logical_service(
            "store.project", "store", "项目存储",
            ["project.read", "project.write"], tier="system",
            critical=True, provides={"projects": len(self.projects.list())},
            metadata={"description": "项目/任务/里程碑"},
        ))
        units.append(self._logical_service(
            "store.memory", "store", "记忆存储",
            ["memory.get", "memory.set"], tier="system",
            provides={"projects": len(self.memory.data)},
            metadata={"description": "按项目隔离的 key/value 记忆"},
        ))
        units.append(self._logical_service(
            "scheduler.0", "scheduler", "调度器",
            ["task.dispatch", "lease.renew"], tier="system",
            metadata={"description": "任务调度与租约续期"},
        ))
        units.append(self._logical_service(
            "gateway.0", "gateway", "Web/SSE 网关",
            ["http", "sse"], tier="system",
            endpoints=[{"name": "http", "transport": "http",
                        "address": f"http://127.0.0.1:{self.config.web.port}"}],
            metadata={"description": "HTTP API、SSE 与静态 UI"},
        ))
        units.append(self._logical_service(
            "context.0", "context", "上下文容器",
            ["context.inject", "plugin.mount"], tier="system",
            metadata={"description": "Cordis-style Context / effect / disposer"},
        ))
        units.append(self._logical_service(
            "approval.0", "approval", "审批中心",
            ["policy.evaluate", "approval.request", "approval.decide"],
            critical=True,
            provides={"pending": self.approvals.pending_count()},
            requires=("store.eventlog",),
            metadata={"description": "能力→风险→策略→审批→授予→审计"},
        ))
        provider = getattr(self, "provider", None)
        llm_state = "ready"
        llm_reason = None
        llm_model = ""
        llm_name = ""
        if provider is None:
            llm_state, llm_reason = "disabled", "未配置 LLM provider"
        else:
            llm_name = str(getattr(provider, "name", "") or "")
            llm_model = str(getattr(provider, "model", "") or "")
            if llm_name == "openai" and not getattr(provider, "api_key", ""):
                llm_state, llm_reason = "degraded", "未配置 API Key"
        units.append(self._logical_service(
            "llm.0", "llm", "LLM 服务",
            ["llm.chat", "llm.models"], state=llm_state, reason=llm_reason,
            endpoints=[{"name": "remote", "transport": "http",
                        "address": str(getattr(provider, "base_url", "") or "")}]
            if provider is not None else [],
            provides={"model": llm_model, "provider": llm_name},
            metadata={"description": "OpenAI 兼容 provider（无状态，可多实例）",
                      "model": llm_model, "provider": llm_name},
        ))
        units.append(self._logical_service(
            "tool.0", "tool", "工具注册表",
            ["tool.catalog", "tool.dispatch"], provides={"tools": len(TOOLS)},
            requires=("approval.0",),
            metadata={"description": "内置工具目录、schema 校验与审批挂钩"},
        ))
        units.append(self._logical_service(
            "skill.0", "skill", "技能注册表",
            ["skill.list", "skill.inject"], state="disabled",
            reason="SkillRegistry 尚未实现（规划 Phase 2）",
            provides={"skills": 0},
            metadata={"description": "skill manifest 目录；单个 skill 不是单元"},
        ))
        units.append(self._logical_service(
            "plugin.0", "plugin", "插件宿主",
            ["plugin.load", "plugin.unload"], provides={"plugins": 0},
            requires=("context.0", "tool.0"),
            metadata={"description": "插件加载器；每个外部插件是 plugin.N"},
        ))
        units.append(self._logical_service(
            "mcp.0", "mcp", "MCP 宿主",
            ["mcp.connect", "mcp.list_tools", "mcp.call_tool"],
            provides={"servers": 0},
            requires=("approval.0", "tool.0"),
            metadata={"description": "MCP server 连接器；每个已配置 server 登记为 mcp.<name>"},
        ))
        # Let optional subsystems contribute or replace descriptors.  The
        # guard prevents a contributor that inspects the unit list from
        # recursing into this method.
        if getattr(self, "extensions", None) and not getattr(
                self, "_describing_units", False):
            self._describing_units = True
            try:
                contributed = extension_units(self.extensions)
            finally:
                self._describing_units = False
            if contributed:
                merged: dict[str, dict] = {
                    str(unit.get("unit_id") or unit.get("work_id")): unit
                    for unit in units
                }
                for unit in contributed:
                    key = str(unit.get("unit_id") or unit.get("work_id"))
                    if key:
                        merged[key] = unit
                units = list(merged.values())
        return units

    def unit_cards(self) -> list[dict]:
        """sys + hub services + every registered worker (the system's ``ps``)."""
        return ([self.sys_unit()] + self.logical_units()
                + [u.to_dict() for u in self.registry.list()])

    def snapshot(self) -> dict:
        try:
            projects = [self.project_card(p.id) for p in self.projects.list()]
        except Exception:
            self.log.exception("project snapshot failed")
            projects = []
        agents = [a.to_dict() for a in self.supervisor.list()]
        units = self.unit_cards()
        # ``/api/state`` is polled constantly: keep the truncated preview and
        # hash only; the full text comes from ``GET /api/approvals/{id}``.
        approvals = [a.to_public_dict()
                     for a in self.approvals.list(status="pending", limit=100)]
        rules = [r.to_dict() for r in self.policy.list_rules(active_only=True)
                 if r.source == "rule"]
        events = [r.to_dict() for r in self.eventlog.tail(80)]
        chat = self.chat.history(80) if hasattr(self, "chat") else []
        context = self.chat.context_usage() if hasattr(self, "chat") else None
        chat_threads = (self.chat.thread_cards()
                        if hasattr(self.chat, "thread_cards") else [])
        chat_active_thread_id = (getattr(self.chat, "active_thread_id", None)
                                 if hasattr(self, "chat") else None)
        leases = [l.to_dict() for l in self.leases.list(active_only=True)]
        info = {
            "name": self.config.system.name,
            "version": self.version,
            "host": self.config.system.host_label,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "transport": self.config.transport.mode,
            "sys_rpc": self.sys_addresses.rpc,
            "sys_events": self.sys_addresses.events,
            "web_port": self.config.web.port,
            "last_seq": self.eventlog.last_seq,
            "llm": {
                "provider": getattr(self.provider, "name", ""),
                "model": getattr(self.provider, "model", ""),
            },
            "stats": self.stats(),
        }
        return {
            "sys": info,
            "units": units,
            "projects": projects,
            "agents": agents,
            "leases": leases,
            "approvals": approvals,
            "rules": rules,
            "events": events,
            "chat": chat,
            "chat_threads": chat_threads,
            "chat_active_thread_id": chat_active_thread_id,
            "context": context,
            "config": self.config.public_dict(),
            "stats": self.stats(),
        }

    def console(self, *, types: list[str] | None = None,
                project_id: str | None = None, limit: int = 200,
                source: str | None = None, agent_id: str | None = None,
                since_ts: int | None = None,
                until_ts: int | None = None) -> list[dict]:
        """Return filtered events oldest-first, searching memory *and* files.

        L7: never derive the window from ``tail()`` first — an old project's
        events may sit outside the newest records.  ``EventLog.query`` applies
        the filters while scanning backwards, so a matching event is found
        regardless of how recently it was appended.
        """
        records = self.eventlog.query(
            types=types, project_id=project_id, limit=limit,
            source=source, agent_id=agent_id, since_ts=since_ts,
            until_ts=until_ts)
        return [r.to_dict() for r in records]


def json_dumps_safe(value: Any) -> str:
    try:
        import json
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return str(value)


def hwinfo() -> dict:
    info: dict[str, Any] = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "hostname": socket.gethostname(),
    }
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            mem = {}
            for line in fh:
                key, _, rest = line.partition(":")
                mem[key.strip()] = rest.strip().split()[0]
        info["mem_total_kb"] = int(mem.get("MemTotal", "0"))
        info["mem_available_kb"] = int(mem.get("MemAvailable", "0"))
    except Exception:
        pass
    try:
        info["loadavg"] = list(os.getloadavg())
    except Exception:
        pass
    try:
        usage = shutil.disk_usage(str(Path.home()))
        info["disk"] = {"total": usage.total, "free": usage.free}
    except Exception:
        pass
    return info
