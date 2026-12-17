"""Tests for the hub-side agent process supervisor."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from stackflowos.agents import supervisor as supervisor_module
from stackflowos.agents.models import Agent
from stackflowos.agents.supervisor import AgentSupervisor
from stackflowos.config import AgentsCfg
from stackflowos.errors import BadRequest, Conflict, NotFound, Unavailable
from stackflowos.kernel.context import Context

TMP_ROOT = Path(__file__).resolve().parent.parent / ".stackflowos" / "tmp"

# Linux caps pids at 4*1024*1024, so this range can never name a real process:
# the fake 4000-style pid must not make ``killpg`` hit an unrelated group.
_FAKE_PID_BASE = 5_000_000


class FakeProc:
    def __init__(self, pid: int, *, exit_on_terminate: bool = True) -> None:
        self.pid = pid
        self.terminated = False
        self.terminate_calls = 0
        self.killed = False
        self.exit_on_terminate = exit_on_terminate
        self.returncode = None

    def terminate(self) -> None:
        self.terminate_calls += 1
        self.terminated = True
        if self.exit_on_terminate:
            self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def poll(self):
        return self.returncode


class FakeRegistry:
    def __init__(self, online_after: int = 1) -> None:
        self.online_after = online_after
        self.polls: dict[str, int] = {}

    def get(self, work_id: str):
        count = self.polls.get(work_id, 0) + 1
        self.polls[work_id] = count
        if count >= self.online_after:
            return SimpleNamespace(work_id=work_id, status="online")
        return None


class FakeAllocator:
    def __init__(self) -> None:
        self.ids: list[str] = []
        self.allocated: dict[str, object] = {}
        self.released: list[str] = []

    def new_work_id(self, kind: str) -> str:
        count = sum(1 for work_id in self.ids
                    if work_id.rsplit(".", 1)[0] == kind)
        work_id = f"{kind}.{count}"
        self.ids.append(work_id)
        return work_id

    def allocate(self, work_id: str):
        addresses = SimpleNamespace(rpc=f"ipc://{work_id}.rpc",
                                    events=f"ipc://{work_id}.events")
        self.allocated[work_id] = addresses
        return addresses

    def release(self, work_id: str) -> None:
        self.released.append(work_id)


class FakeEventLog:
    def __init__(self) -> None:
        self.records: list[tuple[tuple, dict]] = []

    def append(self, *args, **kwargs):
        self.records.append((args, kwargs))

    def types(self) -> list[str]:
        return [record[0][0] for record in self.records]


class SupervisorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=TMP_ROOT))
        self.root = self.tmp / "root"
        self.root.mkdir()
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.registry = FakeRegistry()
        self.allocator = FakeAllocator()
        self.eventlog = FakeEventLog()
        self.popen_calls: list[tuple[list[str], dict]] = []
        self.procs: list[FakeProc] = []
        self.sup = self._make()

    def tearDown(self) -> None:
        for sup in getattr(self, "_supervisors", [self.sup]):
            for handle in list(sup._log_handles.values()):
                try:
                    handle.close()
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make(self, *, config: AgentsCfg | None = None,
              spawn_timeout_s: float = 2.0, control=None,
              token_issuer=None,
              token_revoker=None,
              terminate_grace_s: float = 0.05,
              kill_grace_s: float = 0.05) -> AgentSupervisor:
        sup = AgentSupervisor(
            Context(), registry=self.registry, allocator=self.allocator,
            eventlog=self.eventlog, config=config or AgentsCfg(),
            sys_rpc="ipc://sys.rpc", state_dir=self.state, root=self.root,
            popen_factory=self._popen,
            spawn_timeout_s=spawn_timeout_s, control=control,
            token_issuer=token_issuer, token_revoker=token_revoker,
            terminate_grace_s=terminate_grace_s,
            kill_grace_s=kill_grace_s)
        supervisors = getattr(self, "_supervisors", [])
        supervisors.append(sup)
        self._supervisors = supervisors
        return sup

    def _popen(self, command: list[str], kwargs: dict):
        self.popen_calls.append((command, kwargs))
        proc = FakeProc(pid=_FAKE_PID_BASE + len(self.procs))
        self.procs.append(proc)
        return proc

    # -- command construction --------------------------------------------
    def test_build_command(self) -> None:
        command = self.sup.build_command("coder", "p-1", "t-1", "coder.0")
        self.assertEqual(command[:4],
                         [sys.executable, "-m", "stackflowos.worker", "--sys"])
        self.assertIn("ipc://sys.rpc", command)
        self.assertEqual(command[command.index("--work-id") + 1], "coder.0")
        self.assertEqual(command[command.index("--role") + 1], "coder")
        self.assertEqual(command[command.index("--state-dir") + 1],
                         str(self.state))
        self.assertEqual(command[command.index("--root") + 1], str(self.root))
        self.assertEqual(command[command.index("--project") + 1], "p-1")
        self.assertEqual(command[command.index("--task") + 1], "t-1")

        minimal = self.sup.build_command("lead", None, None, "lead.0")
        self.assertNotIn("--project", minimal)
        self.assertNotIn("--task", minimal)
        self.assertEqual(self.popen_calls, [], "command construction must not spawn")

    # -- spawn ------------------------------------------------------------
    async def test_spawn_waits_for_online_and_tracks_agent(self) -> None:
        self.registry.online_after = 2
        agent = await self.sup.spawn("coder", "p-1", task_id="t-1",
                                     reason="test")
        self.assertRegex(agent.id, r"^agent-coder-1$")
        self.assertEqual(agent.unit_id, "coder.0")
        self.assertEqual(agent.status, "idle")
        self.assertIn("工人", agent.display_name)
        self.assertEqual(self.sup.get(agent.id), agent)
        self.assertEqual(self.allocator.allocated["coder.0"].rpc,
                         "ipc://coder.0.rpc")
        self.assertEqual(self.sup._pids["coder.0"], _FAKE_PID_BASE)
        self.assertEqual(self.sup.stats()["total"], 1)

        command, kwargs = self.popen_calls[0]
        self.assertIn("coder.0", command)
        self.assertEqual(kwargs["cwd"], str(self.root))
        self.assertEqual(kwargs["env"]["SFO_ROOT"], str(self.root))
        self.assertEqual(kwargs["env"]["SFO_STATE_DIR"], str(self.state))
        self.assertIn(str(self.root), kwargs["env"]["PYTHONPATH"])
        log_file = self.state / "logs" / "agents" / "coder.0.log"
        self.assertTrue(log_file.exists())
        self.assertIn("agent.spawned", self.eventlog.types())

    async def test_spawn_timeout_raises_unavailable(self) -> None:
        self.registry.online_after = 10 ** 9
        sup = self._make(spawn_timeout_s=0.25)
        with self.assertRaises(Unavailable):
            await sup.spawn("coder", "p-1")
        self.assertIn("coder.0", self.allocator.released)
        self.assertEqual(len(sup.list()), 1)
        self.assertEqual(sup.list()[0].status, "failed")
        self.assertTrue(self.procs[0].terminated)
        self.assertIn("agent.failed", self.eventlog.types())

    async def test_spawn_rejects_unknown_role_and_queues_at_capacity(self) -> None:
        with self.assertRaises(BadRequest):
            await self.sup.spawn("wizard", "p-1")
        self.assertEqual(self.allocator.ids, [])

        sup = self._make(config=AgentsCfg(max_workers=1, queue_max=1))
        running = await sup.spawn("coder", "p-1")
        self.assertEqual(running.status, "idle")
        # Capacity is no longer an error: the request waits in the queue.
        queued = await sup.spawn("tester", "p-1", task_id="t-2")
        self.assertEqual(queued.status, "queued")
        self.assertIsNone(queued.unit_id)
        self.assertEqual(sup.queue_snapshot()["count"], 1)
        # ... but agents.queue_max still bounds the waiters.
        with self.assertRaises(Conflict):
            await sup.spawn("reviewer", "p-1")
        await sup.close()

    # -- protocol v2 tokens (H3) -----------------------------------------
    async def test_spawn_passes_unit_token_only_through_env(self) -> None:
        issued: list[tuple] = []

        def issue(work_id, project_id, role, agent_id, task_id):
            issued.append((work_id, project_id, role, agent_id, task_id))
            return f"token-{work_id}"

        sup = self._make(token_issuer=issue)
        agent = await sup.spawn("coder", "p-1", task_id="t-1")
        command, kwargs = self.popen_calls[-1]
        self.assertEqual(kwargs["env"]["SFO_UNIT_TOKEN"], "token-coder.0")
        self.assertNotIn("token-coder.0", command)
        self.assertEqual(issued,
                         [("coder.0", "p-1", "coder", agent.id, "t-1")])

    async def test_restart_revokes_old_token_and_issues_a_new_one(self) -> None:
        issued: list[tuple] = []
        revoked: list[str] = []

        def issue(work_id, project_id, role, agent_id, task_id):
            issued.append((work_id, project_id, role, agent_id, task_id))
            return f"token-{work_id}"

        sup = self._make(token_issuer=issue, token_revoker=revoked.append)
        agent = await sup.spawn("coder", "p-1")
        unit = SimpleNamespace(work_id="coder.0", kind="coder", project_id="p-1")
        self.assertTrue(await sup.restart(unit, 1))
        self.assertIn("coder.0", revoked)
        self.assertEqual(issued[-1][0], "coder.1")
        self.assertEqual(self.popen_calls[-1][1]["env"]["SFO_UNIT_TOKEN"],
                         "token-coder.1")
        self.assertEqual(agent.unit_id, "coder.1")

    # -- restart ----------------------------------------------------------
    async def test_restart_reuses_agent_with_new_unit(self) -> None:
        self.registry.online_after = 1
        agent = await self.sup.spawn("coder", "p-1", task_id="t-1")
        old_unit = agent.unit_id
        unit = SimpleNamespace(work_id=old_unit, kind="coder", project_id="p-1")
        self.assertTrue(await self.sup.restart(unit, 1))
        self.assertEqual(agent.unit_id, "coder.1")
        self.assertEqual(agent.status, "idle")
        self.assertEqual(len(self.sup.list()), 1)
        self.assertIn(old_unit, self.allocator.released)
        self.assertIn("agent.spawned", self.eventlog.types())
        spawned = [record for record in self.eventlog.records
                   if record[0][0] == "agent.spawned"]
        self.assertTrue(spawned[-1][0][1].get("restarted"))
        self.assertEqual(spawned[-1][0][1].get("attempt"), 1)

    async def test_restart_unknown_unit_returns_false(self) -> None:
        unit = SimpleNamespace(work_id="coder.99", kind="coder",
                               project_id="p-1")
        self.assertFalse(await self.sup.restart(unit, 1))

    # -- kill -------------------------------------------------------------
    async def test_kill_without_control_terminates_process(self) -> None:
        agent = await self.sup.spawn("coder", "p-1")
        proc = self.procs[0]
        handle = self.sup._log_handles["coder.0"]
        self.assertTrue(await self.sup.kill(agent.id, reason="test"))
        # A well-behaved worker gets exactly one SIGTERM and no SIGKILL.
        self.assertEqual(proc.terminate_calls, 1)
        self.assertFalse(proc.killed)
        self.assertEqual(agent.status, "dead")
        self.assertIn("coder.0", self.allocator.released)
        self.assertIn("agent.terminated", self.eventlog.types())
        self.assertTrue(handle.closed)
        self.assertNotIn("coder.0", self.sup._log_handles)
        self.assertNotIn("coder.0", self.sup._procs)
        self.assertNotIn("coder.0", self.sup._pids)
        self.assertFalse(await self.sup.kill(agent.id))

    async def test_stubborn_worker_is_escalated_to_sigkill(self) -> None:
        agent = await self.sup.spawn("coder", "p-1")
        proc = self.procs[0]
        proc.exit_on_terminate = False  # pretend SIGTERM is ignored
        handle = self.sup._log_handles["coder.0"]
        started = time.monotonic()
        self.assertTrue(await self.sup.kill(agent.id, reason="stubborn"))
        elapsed = time.monotonic() - started
        self.assertEqual(proc.terminate_calls, 1)
        self.assertTrue(proc.killed)
        self.assertIsNotNone(proc.poll())
        self.assertGreaterEqual(elapsed, self.sup.terminate_grace_s)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(agent.status, "dead")
        self.assertTrue(handle.closed)
        self.assertEqual(self.sup._log_handles, {})
        self.assertEqual(self.sup._procs, {})
        self.assertEqual(self.sup._pids, {})

    async def test_terminate_without_killpg_falls_back_to_proc_methods(
            self) -> None:
        agent = await self.sup.spawn("coder", "p-1")
        proc = self.procs[0]
        proc.exit_on_terminate = False
        with mock.patch.object(supervisor_module.os, "killpg", None,
                               create=True):
            self.assertTrue(await self.sup.kill(agent.id, reason="no-killpg"))
        self.assertEqual(proc.terminate_calls, 1)
        self.assertTrue(proc.killed)
        self.assertNotIn("coder.0", self.sup._procs)
        self.assertNotIn("coder.0", self.sup._pids)

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "killpg"),
                         "requires POSIX process groups")
    async def test_terminate_sigkills_real_worker_that_ignores_sigterm(
            self) -> None:
        ready = self.tmp / "sigterm-armed"
        code = (
            "import pathlib, signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "pathlib.Path(%r).write_text('ready')\n"
            "time.sleep(60)\n" % str(ready)
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            deadline = time.monotonic() + 5.0
            while not ready.exists() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertTrue(ready.exists(), "worker never armed SIG_IGN")
            pgid = os.getpgid(proc.pid)
            self.sup._procs["coder.9"] = proc
            self.sup._pids["coder.9"] = proc.pid
            handle = self.sup._open_log("coder.9")
            self.sup.terminate_grace_s = 0.3
            self.sup.kill_grace_s = 0.5
            started = time.monotonic()
            self.assertTrue(await self.sup._terminate("coder.9"))
            elapsed = time.monotonic() - started
            # TERM was ignored, so the grace had to elapse before the whole
            # group was SIGKILLed: bounded, not the production 3s+2s.
            self.assertGreaterEqual(elapsed, 0.3)
            self.assertLess(elapsed, 3.0)
            self.assertEqual(proc.poll(), -signal.SIGKILL)
            with self.assertRaises(ProcessLookupError):
                os.killpg(pgid, 0)
            with self.assertRaises(ProcessLookupError):
                os.kill(proc.pid, 0)
            self.assertTrue(handle.closed)
            self.assertNotIn("coder.9", self.sup._procs)
            self.assertNotIn("coder.9", self.sup._pids)
            self.assertNotIn("coder.9", self.sup._log_handles)
        finally:
            if proc.poll() is None:  # pragma: no cover - only on failure
                proc.kill()
                proc.wait(timeout=5)

    def test_default_grace_values_are_bounded(self) -> None:
        sup = AgentSupervisor(
            Context(), registry=self.registry, allocator=self.allocator,
            eventlog=self.eventlog, config=AgentsCfg(),
            sys_rpc="ipc://sys.rpc", state_dir=self.state, root=self.root)
        self.assertEqual(sup.terminate_grace_s, 3.0)
        self.assertEqual(sup.kill_grace_s, 2.0)

    async def test_restart_closes_replaced_log_handle(self) -> None:
        agent = await self.sup.spawn("coder", "p-1")
        old_handle = self.sup._log_handles["coder.0"]
        unit = SimpleNamespace(work_id="coder.0", kind="coder",
                               project_id="p-1")
        self.assertTrue(await self.sup.restart(unit, 1))
        self.assertTrue(old_handle.closed)
        self.assertNotIn("coder.0", self.sup._log_handles)
        self.assertEqual(agent.unit_id, "coder.1")
        self.assertIn("coder.1", self.sup._log_handles)

    async def test_kill_project_uses_control_and_spares_other_projects(self) -> None:
        calls: list[tuple[str, str, dict]] = []

        async def control(work_id: str, action: str, data: dict) -> None:
            calls.append((work_id, action, data))

        sup = self._make(control=control)
        coder = await sup.spawn("coder", "p-1")
        tester = await sup.spawn("tester", "p-1")
        other = await sup.spawn("coder", "p-2")
        killed = await sup.kill_project("p-1", reason="project_archived")
        self.assertEqual(killed, 2)
        self.assertEqual(coder.status, "dead")
        self.assertEqual(tester.status, "dead")
        self.assertEqual(other.status, "idle")
        self.assertEqual([call[1] for call in calls], ["unit.kill", "unit.kill"])
        self.assertEqual(calls[0][2]["reason"], "project_archived")
        # Control-path kills release their log handles too; the untouched
        # project keeps its own.
        self.assertEqual(set(sup._log_handles), {"coder.1"})

    # -- roster helpers ---------------------------------------------------
    async def test_register_update_finish_and_stats(self) -> None:
        agent = self.sup.register(role="reviewer", project_id="p-1",
                                  unit_id="reviewer.0", model="mock")
        self.assertEqual(agent.id, "agent-reviewer-1")
        self.assertEqual(self.sup.register(role="reviewer", project_id="p-1",
                                           unit_id="reviewer.0"), agent)
        self.assertEqual(len(self.sup.list()), 1)

        updated = self.sup.update(agent.id, {"status": "working",
                                             "stats": {"steps": 2}})
        self.assertEqual(updated.status, "working")
        self.assertEqual(updated.stats["steps"], 2)
        with self.assertRaises(BadRequest):
            self.sup.update(agent.id, {"status": "bogus"})
        with self.assertRaises(BadRequest):
            self.sup.update(agent.id, {"nonsense": 1})

        finished = self.sup.finish(agent.id, "done reviewing")
        self.assertEqual(finished.status, "done")
        self.assertEqual(finished.summary, "done reviewing")
        self.assertIn("agent.finished", self.eventlog.types())
        self.assertEqual(self.sup.stats()["by_role"], {"reviewer": 1})
        with self.assertRaises(NotFound):
            self.sup.get("agent-missing-9")

    # -- persistence ------------------------------------------------------
    async def test_save_and_load_roster(self) -> None:
        agent = await self.sup.spawn("coder", "p-1", task_id="t-1")
        self.assertTrue(self.sup.state_path.exists())
        self.sup.save()

        reloaded = self._make()
        reloaded.load()
        self.assertEqual(reloaded.stats()["total"], 1)
        restored = reloaded.get(agent.id)
        self.assertEqual(restored.unit_id, "coder.0")
        self.assertEqual(restored.task_id, "t-1")
        # Counters continue after a reload.
        new_agent = reloaded.register(role="coder", project_id="p-1",
                                      unit_id="coder.5")
        self.assertEqual(new_agent.id, "agent-coder-2")

    # -- terminal semantics ----------------------------------------------
    async def test_finish_blocked_is_distinct_from_failed(self) -> None:
        agent = await self.sup.spawn("coder", "p-1", task_id="t-1")
        blocked = self.sup.finish(agent.id, "workspace is missing",
                                  status="blocked",
                                  error_code="WORKSPACE_MISSING")
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.error, "workspace is missing")
        self.assertEqual(blocked.error_code, "WORKSPACE_MISSING")
        self.assertIn("agent.blocked", self.eventlog.types())
        self.assertNotIn("agent.failed", self.eventlog.types())
        # The process is terminal, so capacity is released.
        self.assertEqual(self.sup.stats()["running"], 0)

    async def test_finish_failure_without_reason_is_never_silent(self) -> None:
        agent = await self.sup.spawn("coder", "p-1", task_id="t-1")
        failed = self.sup.finish(agent.id, "", status="failed")
        self.assertEqual(failed.status, "failed")
        self.assertTrue(failed.error, "failed must always carry a reason")
        self.assertIn("without a reason", failed.error)
        self.assertIn("agent.failed", self.eventlog.types())

    async def test_finish_done_clears_stale_error(self) -> None:
        agent = await self.sup.spawn("coder", "p-1", task_id="t-1")
        self.sup.update(agent.id, {"status": "working",
                                   "error": "old failure",
                                   "error_code": "OLD"})
        done = self.sup.finish(agent.id, "finished", status="done")
        self.assertEqual(done.status, "done")
        self.assertIsNone(done.error)
        self.assertIsNone(done.error_code)

    # -- reaping finished workers ----------------------------------------
    async def test_reap_exited_cleans_procs_pids_and_log_handle(self) -> None:
        coder = await self.sup.spawn("coder", "p-1")
        tester = await self.sup.spawn("tester", "p-1")
        self.assertEqual({agent.unit_id for agent in (coder, tester)},
                         {"coder.0", "tester.0"})
        coder_proc = self.procs[0]
        coder_handle = self.sup._log_handles["coder.0"]
        tester_handle = self.sup._log_handles["tester.0"]
        # A worker that finished normally exits on its own: the Popen object is
        # still tracked, so its pid slot and log fd used to leak forever.
        coder_proc.returncode = 0

        self.assertEqual(self.sup.reap_exited(), ["coder.0"])
        self.assertNotIn("coder.0", self.sup._procs)
        self.assertNotIn("coder.0", self.sup._pids)
        self.assertNotIn("coder.0", self.sup._log_handles)
        self.assertTrue(coder_handle.closed)
        # The live worker's process/handle and both roster rows are untouched.
        self.assertIn("tester.0", self.sup._procs)
        self.assertIn("tester.0", self.sup._pids)
        self.assertFalse(tester_handle.closed)
        self.assertEqual(len(self.sup.list()), 2)
        self.assertEqual(self.sup.reap_exited(), [])

    async def test_monitor_reaps_exited_even_with_timeouts_disabled(self) -> None:
        sup = self._make(config=AgentsCfg(task_timeout_s=0))
        with mock.patch.object(supervisor_module, "_MONITOR_IDLE_INTERVAL_S",
                               0.02):
            await sup.spawn("coder", "p-1")
            self.assertIsNotNone(sup._monitor_task,
                                 "monitor must run even with timeouts disabled")
            handle = sup._log_handles["coder.0"]
            self.procs[0].returncode = 0
            deadline = time.monotonic() + 2.0
            while "coder.0" in sup._procs and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
        self.assertNotIn("coder.0", sup._procs)
        self.assertNotIn("coder.0", sup._pids)
        self.assertNotIn("coder.0", sup._log_handles)
        self.assertTrue(handle.closed)
        await sup.close()

    # -- fresh work ids / roster retention --------------------------------
    def test_fresh_work_id_skips_historical_roster(self) -> None:
        # Make the allocator hand out ``coder.1`` next, and pretend a dead
        # historical row already owns that unit id.
        self.allocator.ids.append("coder.0")
        self.sup.register(role="coder", project_id="p-1",
                          unit_id="coder.1", status="done")
        self.assertEqual(self.sup.fresh_work_id("coder"), "coder.2")
        self.assertEqual(self.allocator.ids[-1], "coder.2")

    def test_prune_finished_keep_days_removes_only_old_terminal_agents(
            self) -> None:
        now = int(time.time() * 1000)
        day = 86_400_000
        old_done = Agent(id="agent-coder-1", role="coder", project_id="p-1",
                         status="done", last_seen=now - 8 * day)
        recent_done = Agent(id="agent-coder-2", role="coder", project_id="p-1",
                            status="done", last_seen=now - 1 * day)
        old_working = Agent(id="agent-coder-3", role="coder", project_id="p-1",
                            status="working", last_seen=now - 30 * day)
        recent_blocked = Agent(id="agent-coder-4", role="coder",
                               project_id="p-1", status="blocked",
                               last_seen=now - 2 * day)
        aggregator = Agent(id="agent-aggregator-1", role="aggregator",
                           project_id="p-1", status="done",
                           last_seen=now)
        for agent in (old_done, recent_done, old_working, recent_blocked,
                      aggregator):
            self.sup._agents[agent.id] = agent

        self.assertEqual(self.sup.prune_finished(keep_days=7), 1)
        self.assertNotIn(old_done.id, self.sup._agents)
        for kept in (recent_done, old_working, recent_blocked, aggregator):
            self.assertIn(kept.id, self.sup._agents)

        # None / 0 keep the historical aggregator-only cleanup: old terminal
        # rows stay until retention is explicitly positive.
        old_done_2 = Agent(id="agent-coder-5", role="coder", project_id="p-1",
                           status="done", last_seen=now - 20 * day)
        self.sup._agents[old_done_2.id] = old_done_2
        self.assertEqual(self.sup.prune_finished(), 0)
        self.assertIn(old_done_2.id, self.sup._agents)
        self.assertEqual(self.sup.prune_finished(keep_days=0), 0)
        self.assertIn(old_done_2.id, self.sup._agents)
        self.assertEqual(self.sup.prune_finished(keep_days=7), 1)
        self.assertNotIn(old_done_2.id, self.sup._agents)

    def test_prune_finished_retires_unit_ids_across_restart(self) -> None:
        now = int(time.time() * 1000)
        day = 86_400_000
        self.sup.register(role="coder", project_id="p-1",
                          unit_id="coder.31", status="done")
        self.sup._agents["agent-coder-1"].last_seen = now - 10 * day
        self.assertEqual(self.sup.prune_finished(keep_days=7), 1)
        self.assertIn("coder.31", self.sup.retired_unit_ids)
        self.assertNotIn("agent-coder-1", self.sup._agents)

        # The allocator's next candidate is coder.31; the retired id must be
        # skipped even though its roster row is gone.
        self.allocator.ids = [f"coder.{index}" for index in range(31)]
        self.assertEqual(self.sup.fresh_work_id("coder"), "coder.32")

        # Restart: a fresh supervisor loads the snapshot and a fresh allocator
        # restarts its counter at zero, yet must still avoid coder.31.
        reloaded = self._make()
        reloaded.allocator = FakeAllocator()
        reloaded.allocator.ids = [f"coder.{index}" for index in range(31)]
        reloaded.load()
        self.assertIn("coder.31", reloaded.retired_unit_ids)
        self.assertEqual(reloaded.fresh_work_id("coder"), "coder.32")



if __name__ == "__main__":  # pragma: no cover
    unittest.main()
