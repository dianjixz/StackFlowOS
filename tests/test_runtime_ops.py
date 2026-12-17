"""Runtime/ops fixes: unit allocation, event latest, approvals, close hooks,
and boot-time cleanup (roster retention + tmp scratch)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from stackflowos import extensions
from stackflowos.agents.models import Agent
from stackflowos.app import App
from stackflowos.config import (AgentsCfg, Config, StorageCfg, default_root)
from stackflowos.errors import ConfigError
from stackflowos.web.api import WebAPI

REPO = default_root()
TMP_ROOT = REPO / ".stackflowos" / "tmp"


class RuntimeOpsAppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=str(TMP_ROOT))
        self.root = Path(self._tmp.name).resolve()
        self.app = App(Config.load(root=self.root,
                                   state_dir=self.root / "state"))
        await self.app.start()

    async def asyncTearDown(self) -> None:
        await self.app.stop()
        self._tmp.cleanup()

    # -- item 5: unit.allocate must not reuse historical roster ids --------
    async def test_unit_allocate_skips_historical_roster_id(self) -> None:
        # The allocator's in-memory counter restarts at zero each boot, so its
        # first candidate is coder.1.  A historical roster row owns that id.
        self.app.supervisor.register(role="coder", project_id="p-1",
                                     unit_id="coder.1", status="done")
        first = await self.app.handle_rpc_action(
            "unit.allocate", {"kind": "coder"}, src="operator")
        second = await self.app.handle_rpc_action(
            "unit.allocate", {"kind": "coder"}, src="operator")
        self.assertNotEqual(first["work_id"], "coder.1")
        self.assertNotEqual(second["work_id"], "coder.1")
        self.assertNotEqual(first["work_id"], second["work_id"])
        for allocation in (first, second):
            self.assertTrue(str(allocation["work_id"]).startswith("coder."))
            self.assertIsNotNone(
                self.app.allocator.addresses(allocation["work_id"]))
            self.assertTrue(allocation["rpc_address"])

    # -- item 4: event.query latest semantics ------------------------------
    async def test_event_since_latest_returns_newest_records(self) -> None:
        records = [
            self.app.eventlog.append("test.event", {"i": index}, source="test",
                                     project_id="p-1")
            for index in range(30)
        ]
        latest = await self.app.handle_rpc_action(
            "event.since",
            {"project_id": "p-1", "limit": 5, "latest": True},
            src="operator")
        events = latest["events"]
        self.assertEqual([row["data"]["i"] for row in events],
                         [25, 26, 27, 28, 29])
        self.assertEqual([row["seq"] for row in events],
                         sorted(row["seq"] for row in events),
                         "latest must still be oldest-first")
        self.assertTrue(all(row["project_id"] == "p-1" for row in events))

        # An explicit seq>0 cursor keeps the incremental contract.
        incremental = await self.app.handle_rpc_action(
            "event.since",
            {"project_id": "p-1", "seq": records[24].seq, "limit": 5,
             "latest": True},
            src="operator")
        self.assertEqual([row["data"]["i"] for row in incremental["events"]],
                         [25, 26, 27, 28, 29])

        # Filters keep working and also return the newest matches.
        filtered = await self.app.handle_rpc_action(
            "event.since",
            {"project_id": "p-1", "latest": True, "types": "test.event",
             "limit": 3},
            src="operator")
        self.assertEqual([row["data"]["i"] for row in filtered["events"]],
                         [27, 28, 29])

        # Without latest the historical since(0) semantics are unchanged.
        oldest = await self.app.handle_rpc_action(
            "event.since", {"project_id": "p-1", "limit": 5}, src="operator")
        self.assertEqual([row["data"]["i"] for row in oldest["events"]],
                         [0, 1, 2, 3, 4])

    # -- item 8: approval timeout visibility + notify defaults -------------
    async def test_approvals_api_exposes_timeouts_and_notify_defaults(
            self) -> None:
        notify = self.app.config.observability.notify_events
        for event_type in ("approval.requested", "approval.expired",
                           "approval.timeout", "failure.detected",
                           "agent.failed", "sys.booted", "sys.shutdown"):
            self.assertIn(event_type, notify)
        # Historic entries with no emitter must not be shipped as defaults.
        self.assertNotIn("unit.failed", notify)
        self.assertNotIn("approval.created", notify)

        card = await self.app.create_project("审批超时", "timeout visibility",
                                             spawn_lead=False)
        request = self.app.approvals.request(
            "agent-coder-1", "shell.exec",
            {"cwd": card["workspace"], "command": "echo hi"},
            project_id=card["id"], reason="timeout test", preview="echo hi",
            ttl_s=1)
        self.assertEqual(request.status, "pending")
        self.app.approvals.sweep(now_ms=request.expires_at + 1)

        api = WebAPI(self.app)
        status, payload = await api.handle("GET", "/api/approvals", {}, b"")
        self.assertEqual(status, 200, payload)
        data = payload["data"]
        self.assertIn("timeouts", data)
        queue = data["timeouts"]
        self.assertEqual(len(queue), 1)
        entry = queue[0]
        self.assertEqual(entry["request_id"], request.id)
        self.assertEqual(entry["source"], "sweep")
        for key in ("request_id", "principal", "capability", "risk",
                    "project_id", "expired_at", "source"):
            self.assertIn(key, entry)

    # -- item 7: archive/delete/complete notify extensions -----------------
    async def test_project_close_notifies_extensions(self) -> None:
        calls: list[tuple[str, str]] = []

        class FakeCloseExtension:
            name = "fake_close"

            async def on_project_closed(self, project_id: str,
                                        reason: str) -> None:
                calls.append((project_id, reason))

        self.app.extensions.append(FakeCloseExtension())
        archived = await self.app.create_project("Archive Me", "a",
                                                 spawn_lead=False)
        completed = await self.app.create_project("Complete Me", "c",
                                                  spawn_lead=False)
        deleted = await self.app.create_project("Delete Me", "d",
                                                spawn_lead=False)
        await self.app.archive_project(archived["id"])
        await self.app.complete_project(completed["id"])
        await self.app.delete_project(deleted["id"], confirm=deleted["name"])
        self.assertIn((archived["id"], "project_archived"), calls)
        self.assertIn((completed["id"], "project_completed"), calls)
        self.assertIn((deleted["id"], "project_deleted"), calls)


class ProjectCloseHelperTests(unittest.IsolatedAsyncioTestCase):
    async def test_notify_project_closed_isolates_failures(self) -> None:
        calls: list[tuple] = []

        class SyncExtension:
            name = "sync"

            def on_project_closed(self, project_id: str, reason: str) -> None:
                calls.append(("sync", project_id, reason))

        class BrokenExtension:
            name = "broken"

            async def on_project_closed(self, project_id: str,
                                        reason: str) -> None:
                raise RuntimeError("boom")

        class AsyncExtension:
            name = "async"

            async def on_project_closed(self, project_id: str,
                                        reason: str) -> None:
                calls.append(("async", project_id, reason))

        with self.assertLogs("sfo.extensions", level="ERROR"):
            await extensions.notify_project_closed(
                [BrokenExtension(), SyncExtension(), AsyncExtension()],
                "p-7", "project_deleted")
        self.assertIn(("sync", "p-7", "project_deleted"), calls)
        self.assertIn(("async", "p-7", "project_deleted"), calls)


class AppBootCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=str(TMP_ROOT))
        self.root = Path(self._tmp.name).resolve()
        self.apps: list[App] = []

    async def asyncTearDown(self) -> None:
        for app in self.apps:
            try:
                await app.stop()
            except Exception:
                pass
        self._tmp.cleanup()

    async def _start(self, cfg: Config) -> App:
        app = App(cfg)
        await app.start()
        self.apps.append(app)
        return app

    def test_new_config_defaults(self) -> None:
        self.assertEqual(AgentsCfg().roster_retention_days, 7.0)
        self.assertEqual(StorageCfg().tmp_keep_days, 7.0)
        cfg = Config.load(root=self.root / "defaults",
                          state_dir=self.root / "defaults" / "state")
        self.assertEqual(cfg.agents.roster_retention_days, 7.0)
        self.assertEqual(cfg.storage.tmp_keep_days, 7.0)
        with self.assertRaises(ConfigError):
            cfg.with_overrides({"agents": {"roster_retention_days": -1}})
        with self.assertRaises(ConfigError):
            cfg.with_overrides({"storage": {"tmp_keep_days": -0.5}})

    async def test_boot_sweeps_stale_tmp_entries(self) -> None:
        root = self.root / "sweep"
        cfg = Config.load(root=root, state_dir=root / "state")
        tmp = cfg.paths.tmp_dir
        old_dir = tmp / "old-run"
        old_dir.mkdir()
        (old_dir / "payload").write_text("old", "utf-8")
        fresh_dir = tmp / "fresh-run"
        fresh_dir.mkdir()
        old_time = time.time() - 10 * 86_400
        os.utime(old_dir, (old_time, old_time))

        app = await self._start(cfg)
        self.assertFalse(old_dir.exists())
        self.assertTrue(fresh_dir.exists())
        self.assertEqual(app._cleanup_tmp_dir(), [])  # nothing left to sweep

    async def test_boot_respects_disabled_tmp_keep_days(self) -> None:
        root = self.root / "disabled-tmp"
        cfg = Config.load(root=root, state_dir=root / "state")
        cfg.storage.tmp_keep_days = 0
        old_dir = cfg.paths.tmp_dir / "old-run"
        old_dir.mkdir()
        old_time = time.time() - 10 * 86_400
        os.utime(old_dir, (old_time, old_time))
        await self._start(cfg)
        self.assertTrue(old_dir.exists())

    async def _start_with_agents(self, root: Path,
                                 agents: list[Agent]) -> App:
        cfg = Config.load(root=root, state_dir=root / "state")
        state_file = cfg.paths.state_dir / "state" / "agents.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps({
            "agents": [agent.to_dict() for agent in agents],
            "counters": {}, "queue": {},
        }), "utf-8")
        return await self._start(cfg)

    async def test_boot_prunes_old_terminal_roster_rows(self) -> None:
        now = int(time.time() * 1000)
        day = 86_400_000
        old_done = Agent(id="agent-coder-1", role="coder", project_id="p-1",
                         status="done", last_seen=now - 8 * day)
        recent_done = Agent(id="agent-coder-2", role="coder", project_id="p-1",
                            status="done", last_seen=now - day)
        app = await self._start_with_agents(
            self.root / "roster", [old_done, recent_done])
        remaining = {agent.id for agent in app.supervisor.list()}
        self.assertNotIn(old_done.id, remaining)
        self.assertIn(recent_done.id, remaining)

    async def test_boot_roster_retention_zero_disables_pruning(self) -> None:
        now = int(time.time() * 1000)
        old_done = Agent(id="agent-coder-1", role="coder", project_id="p-1",
                         status="done", last_seen=now - 30 * 86_400_000)
        root = self.root / "roster-off"
        cfg = Config.load(root=root, state_dir=root / "state")
        cfg.agents.roster_retention_days = 0
        state_file = cfg.paths.state_dir / "state" / "agents.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps({
            "agents": [old_done.to_dict()], "counters": {}, "queue": {},
        }), "utf-8")
        app = await self._start(cfg)
        self.assertIn(old_done.id,
                      {agent.id for agent in app.supervisor.list()})

    async def test_boot_prune_retires_unit_id_for_future_allocations(
            self) -> None:
        now = int(time.time() * 1000)
        old_done = Agent(id="agent-coder-1", role="coder", project_id="p-1",
                         unit_id="coder.1", status="done",
                         last_seen=now - 30 * 86_400_000)
        root = self.root / "retired"
        app = await self._start_with_agents(root, [old_done])
        self.assertIn("coder.1", app.supervisor.retired_unit_ids)
        await app.stop()
        self.apps.remove(app)

        # Restart: the pruned row is gone, but the retired unit id survives in
        # agents.json and the new allocator counter (starting at zero) must not
        # hand ``coder.1`` out again.
        restarted = await self._start(
            Config.load(root=root, state_dir=root / "state"))
        self.assertIn("coder.1", restarted.supervisor.retired_unit_ids)
        allocation = await restarted.handle_rpc_action(
            "unit.allocate", {"kind": "coder"}, src="operator")
        self.assertNotEqual(allocation["work_id"], "coder.1")
        self.assertEqual(allocation["work_id"], "coder.2")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
