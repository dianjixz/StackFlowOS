"""Worker unit: one agent per process.

The process is the isolation boundary. It connects to the hub over the same
pynng wire protocol used for IPC and TCP, registers itself as a unit, then
runs one agent loop. When the loop finishes the process exits; when the hub
dies the heartbeat fails and the process gives up instead of lingering.

CLI (used by AgentSupervisor):

    python -m stackflowos.worker --sys <rpc> --work-id coder.3 --role coder \
        --project p-1 [--task t-2] --state-dir <dir> --root <dir>
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import signal
import socket
import sys
import time
from pathlib import Path
from typing import Any

from ..agents import Agent, AgentRunner, MockBrain, ToolExecutor
from ..agents.api import SysAPI
from ..agents.hotreload import install_config_reload
from ..agents.sandbox import apply_process_sandbox
from ..ai import make_provider
from ..config import Config
from ..transport import RpcClient, UnitAddresses, UnitTransport
from ..util.logging import get_logger, setup_logging


class RemoteSys(SysAPI):
    """SysAPI implementation backed by the unit transport."""

    def __init__(self, transport: UnitTransport) -> None:
        self.transport = transport

    SLOW_ACTIONS = {
        "agent.spawn": 45.0,
        "project.create": 30.0,
        "unit.kill": 15.0,
        "agent.kill": 15.0,
    }

    async def call(self, action: str, data: dict | None = None, *,
                   timeout: float | None = None) -> dict:
        if timeout is None:
            timeout = self.SLOW_ACTIONS.get(action)
        return await self.transport.call(action, data or {}, timeout=timeout)


def worker_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stackflowos-worker")
    parser.add_argument("--sys", required=True, help="hub sys rpc address")
    parser.add_argument("--work-id", required=True, help="allocated work id")
    parser.add_argument("--role", required=True)
    parser.add_argument("--project")
    parser.add_argument("--task")
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--root", required=True)
    parser.add_argument("--label", default="")
    return parser


async def run_worker(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    state_dir = Path(args.state_dir).resolve()
    os.environ["SFO_ROOT"] = str(root)
    os.environ["SFO_STATE_DIR"] = str(state_dir)
    cfg = Config.load(root=root, state_dir=state_dir)
    setup_logging("INFO", cfg.paths.log_file)
    log = get_logger(f"worker.{args.role}")
    # Token/cost accounting is process-wide: bind the worker's LLM runtime to
    # the hub's shared state dir before any provider/brain is built, so worker
    # usage reaches the hub's llm_usage aggregates and budget checks.
    _configure_llm_usage(cfg)
    log.info("worker boot: work_id=%s role=%s project=%s task=%s",
             args.work_id, args.role, args.project, args.task)

    work_id = args.work_id

    # Protocol v2 identity: the supervisor/attach path hands the unit token
    # through the environment, never argv (which shows up in ps/logs). The
    # hub derives our principal from it; ``src`` is display-only.
    unit_token = os.environ.get("SFO_UNIT_TOKEN") or ""
    auth = {"kind": "unit", "id": work_id, "token": unit_token} if unit_token else None
    if auth is None:
        log.warning("SFO_UNIT_TOKEN is not set; an authenticated v2 hub will "
                    "reject this unit with UNAUTHORIZED")

    # Bootstrap: ask the hub where this unit should bind its sockets.
    boot = RpcClient(args.sys, src=work_id, dst="sys", auth=auth,
                     timeout=cfg.transport.rpc_timeout_s)
    await boot.start()
    try:
        info = await boot.call("unit.addresses", {"work_id": work_id})
    finally:
        await boot.stop()
    addresses = UnitAddresses(work_id=work_id,
                              rpc=info["rpc_address"],
                              events=info["events_address"])
    unit = UnitTransport(sys_rpc=args.sys, work_id=work_id, addresses=addresses,
                         events_target=info["sys_events_address"],
                         auth=auth,
                         logger=get_logger(f"unit.{work_id}"))
    sys_api = RemoteSys(unit)

    stop_event = asyncio.Event()
    state = {"paused": False, "killed": False, "status": "booting", "step": 0}

    async def on_pause(data: dict | None = None) -> dict:
        state["paused"] = True
        runner_ref = state.get("runner")
        if runner_ref is not None:
            runner_ref.pause()
        # X2: audit events go through the authenticated ``event.append`` RPC
        # (the hub never trusts an unauthenticated PUB frame from us).
        try:
            await sys_api.call("event.append", {
                "type": "unit.paused",
                "data": {"reason": (data or {}).get("reason", "")},
            })
        except Exception:
            log.debug("unit.paused event append failed", exc_info=True)
        return {"paused": True}

    async def on_resume(data: dict | None = None) -> dict:
        state["paused"] = False
        runner_ref = state.get("runner")
        if runner_ref is not None:
            runner_ref.resume()
        return {"paused": False}

    async def on_kill(data: dict | None = None) -> dict:
        state["killed"] = True
        runner_ref = state.get("runner")
        if runner_ref is not None:
            runner_ref.kill()
        # A runner blocked in a tool call/approval poll must be interrupted;
        # the flag alone is only checked between steps.
        run_task = state.get("run_task")
        if run_task is not None and not run_task.done():
            run_task.cancel()
        stop_event.set()
        return {"killed": True}

    async def on_status(data: dict | None = None) -> dict:
        return {
            "work_id": work_id,
            "role": args.role,
            "agent_id": state.get("agent_id"),
            "task_id": state.get("task_id"),
            "status": state["status"],
            "step": state["step"],
            "paused": state["paused"],
            "sandbox": state.get("sandbox"),
        }

    def _wrap(fn):
        async def _handler(env):
            data = env.data if isinstance(env.data, dict) else {}
            return await fn(data)
        return _handler

    unit.register_action("unit.pause", _wrap(on_pause))
    unit.register_action("unit.resume", _wrap(on_resume))
    unit.register_action("unit.kill", _wrap(on_kill))
    unit.register_action("unit.status", _wrap(on_status))

    await unit.start()
    # Live config: the hub pushes ``unit.configure`` (limits/model/provider,
    # never secrets); with agents.config_reload_s > 0 we also reconcile by
    # polling sys.config.get through the existing RPC client.
    reloader = install_config_reload(
        unit, cfg, sys=sys_api, logger=log,
        rebuild_brain=lambda: _make_brain(
            args.role, cfg, scope=str(state.get("agent_id") or "")))
    agent: Agent | None = None
    runner: AgentRunner | None = None
    heartbeat_task: asyncio.Task | None = None
    try:
        project: dict | None = None
        if args.project:
            try:
                project = await sys_api.call("project.get", {"project_id": args.project})
            except Exception as exc:
                log.warning("could not load project %s: %s", args.project, exc)
                project = None

        workspace_dir = (Path(project["workspace"]) if project and project.get("workspace")
                         else state_dir / "agents" / work_id)
        if not (project and project.get("workspace")):
            workspace_dir.mkdir(parents=True, exist_ok=True)
        read_only = bool(project and project.get("workspace_mode") == "attached-ro")

        # OS sandbox for the worker process itself (security.sandbox): write
        # only the project workspace + state tmp/logs, reads everywhere.  The
        # module is optional; a missing/failing sandbox is reported and the
        # worker keeps running unsandboxed (never blocks the hub).
        writable_paths = [workspace_dir, cfg.paths.tmp_dir,
                          cfg.paths.logs_dir / "agents"]
        for path in writable_paths:
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError:  # pragma: no cover - read-only state dir
                pass
        sandbox_report = apply_process_sandbox(
            cfg.security, writable_paths, logger=log)
        state["sandbox"] = sandbox_report
        if sandbox_report.get("status") == "applied":
            log.info("worker sandbox applied: backend=%s writable=%s",
                     sandbox_report.get("backend"), writable_paths)
        elif sandbox_report.get("mode") not in (None, "off"):
            log.warning("worker sandbox not applied (%s): %s",
                        sandbox_report.get("status"),
                        sandbox_report.get("reason"))

        abilities = _abilities_for(args.role)
        await sys_api.call("unit.register", {
            "work_id": work_id,
            "kind": args.role,
            "label": args.label or args.role,
            "project_id": args.project,
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "transport": cfg.transport.mode,
            "rpc_address": addresses.rpc,
            "events_address": addresses.events,
            "abilities": abilities,
            "hwinfo": {"python": sys.version.split()[0], "platform": sys.platform},
            "started_at": int(time.time() * 1000),
            "metadata": {"role": args.role, "task_id": args.task,
                         "sandbox": sandbox_report},
        })

        agent_data = await sys_api.call("agent.register", {
            "role": args.role,
            "project_id": args.project,
            "unit_id": work_id,
            "task_id": args.task,
            "model": cfg.llm.model if cfg.llm.provider != "mock" else "mock",
        })
        agent = Agent.from_dict(agent_data)
        state["agent_id"] = agent.id
        state["task_id"] = agent.task_id
        state["status"] = "idle"
        try:
            await sys_api.call("event.append", {
                "type": "agent.registered",
                "data": {"agent_id": agent.id, "role": agent.role},
            })
        except Exception:
            log.debug("agent.registered event append failed", exc_info=True)

        executor = ToolExecutor(sys_api, agent=agent, workspace=workspace_dir,
                                security_config=cfg.security,
                                logger=get_logger(f"tools.{work_id}"),
                                read_only=read_only,
                                deny_paths=[
                                    cfg.paths.config_file,
                                    cfg.paths.state_dir / "state",
                                    cfg.paths.events_dir,
                                    cfg.paths.logs_dir,
                                    cfg.paths.run_dir,
                                    cfg.paths.tmp_dir,
                                ])
        brain = _make_brain(args.role, cfg, scope=agent.id)
        runner = AgentRunner(sys_api, agent, brain, executor, config=cfg.agents,
                             logger=get_logger(f"agent.{work_id}"),
                             workspace=workspace_dir)
        reloader.runner = runner
        reloader.executor = executor
        reloader.agent = agent
        state["runner"] = runner
        state["status"] = "working"

        async def heartbeat_loop() -> None:
            failures = 0
            while not stop_event.is_set():
                await asyncio.sleep(cfg.agents.heartbeat_s)
                try:
                    await sys_api.call("unit.heartbeat", {
                        "work_id": work_id,
                        "stats": {"step": runner.steps if runner else 0,
                                  "status": state["status"]},
                    })
                    failures = 0
                except Exception as exc:
                    failures += 1
                    log.debug("heartbeat failed (%d): %s", failures, exc)
                    if failures >= 3:
                        log.warning("hub unreachable; worker exiting")
                        stop_event.set()
                        runner.kill()
                        return

        heartbeat_task = asyncio.create_task(heartbeat_loop())

        run_task = asyncio.create_task(runner.run())
        state["run_task"] = run_task
        stop_waiter = asyncio.create_task(stop_event.wait())
        done, _pending = await asyncio.wait({run_task, stop_waiter},
                                            return_when=asyncio.FIRST_COMPLETED)
        if run_task in done:
            try:
                result = run_task.result()
            except asyncio.CancelledError:
                state["status"] = "killed"
                log.info("agent cancelled by unit.kill")
            else:
                state["status"] = result.status
                log.info("agent finished: %s (%s steps)", result.status, result.steps)
        else:
            runner.kill()
            try:
                result = await asyncio.wait_for(run_task, timeout=5.0)
                state["status"] = result.status
            except Exception:
                state["status"] = "killed"
        stop_waiter.cancel()
        try:
            await sys_api.call("unit.release", {"work_id": work_id,
                                                "reason": "agent_finished"})
        except Exception:
            log.debug("unit.release failed", exc_info=True)
        return 0
    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            await reloader.stop()
        except Exception:
            log.debug("config reloader stop failed", exc_info=True)
        try:
            await unit.stop()
        except Exception:
            log.debug("unit transport stop failed", exc_info=True)
        _close_context()
        log.info("worker exit: %s", work_id)


def _configure_llm_usage(cfg: Config) -> Any:
    """Point this process's LLM runtime at the shared state directory.

    The worker is a separate process with its own ``get_runtime()``; without
    this the provider records usage into memory only, so the hub's
    ``llm_usage``/cost/budget view silently ignored every worker call.
    ``--state-dir`` is the same directory the hub/supervisor uses, so the
    worker writes ``<state_dir>/state/llm_usage.json`` and the hub tracker
    refreshes from that shared file (see ``UsageTracker._refresh_locked``).
    """
    from ..ai.telemetry import get_runtime

    runtime = get_runtime()
    state_dir = getattr(getattr(cfg, "paths", None), "state_dir", None)
    if state_dir is None:
        return runtime
    try:
        runtime.configure(state_dir=state_dir)
    except Exception:  # noqa: BLE001 - accounting must never block a worker
        get_logger("worker").debug("could not configure llm usage runtime",
                                   exc_info=True)
    return runtime


def _skill_token_budget(cfg: Config) -> int:
    """Resolve the skill-injection token budget from the skills config.

    ``skills.inject_max_tokens`` wins when set; otherwise the legacy
    ``inject_max_chars`` is converted with the shared chars/3 estimator so
    token accounting and truncation use a single convention.
    """
    from ..ai.telemetry import CHARS_PER_TOKEN

    skills = getattr(cfg, "skills", None)
    explicit = int(getattr(skills, "inject_max_tokens", 0) or 0)
    if explicit > 0:
        return explicit
    chars = int(getattr(skills, "inject_max_chars", 8000) or 8000)
    return max(1, math.ceil(chars / CHARS_PER_TOKEN))


def _make_skill_renderer(cfg: Config):
    """Build a worker-local skill prompt renderer.

    The hub owns the live SkillRegistry, but a worker is a separate process
    (and may run on a remote machine) so it re-scans the same state directory
    and skill roots instead of asking the hub on every step.  The scan is
    cached briefly; enable/disable changes reach the next task.
    """
    from ..skills import SkillRegistry

    class _Paths:
        def __init__(self, state_dir: Path) -> None:
            self.state_dir = state_dir

    class _SkillApp:
        def __init__(self, config: Config) -> None:
            self.config = config
            self.paths = _Paths(config.paths.state_dir)
            self.ctx = None
            self.eventlog = None
            self.log = get_logger("skills.worker")

    cache: dict[str, Any] = {"registry": None, "at": 0.0}

    def render(project_id: str | None, role: str | None,
               prompt: str | None) -> str:
        now = time.monotonic()
        registry = cache.get("registry")
        if registry is None or now - float(cache.get("at") or 0.0) > 15.0:
            registry = SkillRegistry(_SkillApp(cfg))
            try:
                registry.scan()
            except Exception:  # noqa: BLE001 - skills are optional context
                get_logger("worker").debug("skill scan failed", exc_info=True)
                registry = None
            cache["registry"] = registry
            cache["at"] = now
        if registry is None:
            return ""
        # Pass a character cap derived from the token budget so the registry's
        # internal character cut and the brain's token clip agree on the same
        # effective limit (both go through the shared estimator).
        from ..ai.telemetry import tokens_to_chars

        max_chars = tokens_to_chars(_skill_token_budget(cfg))
        try:
            return registry.render_injection(
                project_id=project_id, role=role, prompt=prompt,
                max_chars=max_chars)
        except Exception:  # noqa: BLE001
            get_logger("worker").debug("skill render failed", exc_info=True)
            return ""

    return render


#: One SQLite context store per worker process (WAL + busy timeout), shared by
#: every brain rebuild in this process.  ``None`` until first use.
_CONTEXT_STORE: dict[str, Any] = {"store": None, "path": ""}


def _context_store(cfg: Config):
    """The process-wide agent-context store, or ``None`` when disabled."""
    backend = str(getattr(cfg.agents, "context_backend", "sqlite") or "sqlite").lower()
    if backend != "sqlite":
        return None
    configured = str(getattr(cfg.agents, "context_path", "") or "").strip()
    path = Path(configured).expanduser() if configured else (
        Path(cfg.paths.state_dir) / "agent-context.db")
    if _CONTEXT_STORE["store"] is not None and _CONTEXT_STORE["path"] == str(path):
        return _CONTEXT_STORE["store"]
    try:
        from ..agents.context import AgentContextStore
        store = AgentContextStore(
            path,
            max_tokens=int(getattr(cfg.agents, "context_max_tokens", 20_000) or 20_000),
            compact_at=float(getattr(cfg.agents, "context_compact_at", 0.75) or 0.75),
            keep_tail=int(getattr(cfg.agents, "context_keep_tail", 6) or 6),
        )
    except Exception:  # noqa: BLE001 - context is an optimisation, not a gate
        get_logger("worker").warning("agent context store unavailable; "
                                     "continuing in memory", exc_info=True)
        return None
    _CONTEXT_STORE["store"] = store
    _CONTEXT_STORE["path"] = str(path)
    return store


def _close_context() -> None:
    store = _CONTEXT_STORE.get("store")
    _CONTEXT_STORE["store"] = None
    _CONTEXT_STORE["path"] = ""
    if store is not None:
        try:
            store.close()
        except Exception:  # noqa: BLE001
            get_logger("worker").debug("context store close failed", exc_info=True)


def _make_brain(role: str, cfg: Config, *, scope: str = ""):
    # A router/fallback configuration is meaningful even when the primary
    # provider is still the offline mock (e.g. only some roles use a real
    # model), so do not gate solely on the primary provider name.
    if (cfg.llm.provider != "mock"
            or getattr(cfg.llm, "routes", None)
            or getattr(cfg.llm, "fallback", None)):
        try:
            from ..ai.llm import LLMBrain
            # Usage must land in the shared hub state, not just this process.
            _configure_llm_usage(cfg)
            provider = make_provider(cfg.llm)
            return LLMBrain(provider, role, max_steps=cfg.agents.max_steps,
                            skill_renderer=_make_skill_renderer(cfg),
                            skill_max_tokens=_skill_token_budget(cfg),
                            context_store=_context_store(cfg),
                            context_scope=str(scope or ""))
        except Exception:
            get_logger("worker").exception("LLM brain unavailable; falling back to mock")
    return MockBrain(role, max_steps=cfg.agents.max_steps)


def _abilities_for(role: str) -> list[dict]:
    try:
        from ..agents.roles import get_role
        from ..agents.tools import TOOLS
        role_def = get_role(role)
    except Exception:
        return []
    abilities = []
    for tool_name in role_def.tools:
        spec = TOOLS.get(tool_name)
        if spec is not None:
            abilities.append({"name": spec.capability, "tool": tool_name,
                              "scope": "project"})
    unique = {(a["name"], a["tool"]): a for a in abilities}
    return list(unique.values())


def main(argv: list[str] | None = None) -> int:
    args = worker_parser().parse_args(argv)

    async def _run() -> int:
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()

        def _signal(*_args):
            if task is not None:
                task.cancel()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _signal)
            except NotImplementedError:  # pragma: no cover
                pass
        try:
            return await run_worker(args)
        except asyncio.CancelledError:
            return 0

    return asyncio.run(_run())


if __name__ == "__main__":
    raise SystemExit(main())
