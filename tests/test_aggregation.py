"""Scheduled aggregation must be change-driven, not a 4-minute loop."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from stackflowos.agents.models import Agent
from stackflowos.agents.roles import ROLES
from stackflowos.app import App
from stackflowos.config import Config, default_root

REPO = default_root()


class AggregationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    async def test_signature_changes_only_with_task_shape(self):
        card = await self.app.create_project("聚合测试", "signature",
                                             spawn_lead=False)
        task = self.app.projects.add_task(card["id"], "任务", "描述",
                                                role="coder")
        project = self.app.projects.get(card["id"])
        first = self.app.aggregation_signature(project, [task])
        self.assertEqual(first, self.app.aggregation_signature(project, [task]))
        task.status = "doing"
        task.updated_at += 1
        second = self.app.aggregation_signature(project, [task])
        self.assertNotEqual(first, second)

    async def test_prune_keeps_recent_aggregators_only(self):
        card = await self.app.create_project("聚合清理", "prune",
                                             spawn_lead=False)
        for index in range(12):
            agent = Agent(
                id=f"agent-aggregator-{index}", role="aggregator",
                project_id=card["id"], status="done",
                created_at=1_000 + index, last_seen=1_000 + index)
            self.app.supervisor._agents[agent.id] = agent
        removed = self.app.supervisor.prune_finished(keep_aggregators=5)
        self.assertEqual(removed, 7)
        remaining = [a for a in self.app.supervisor.list(project_id=card["id"])
                     if a.role == "aggregator"]
        self.assertEqual(len(remaining), 5)
        self.assertEqual({a.id for a in remaining},
                         {f"agent-aggregator-{i}" for i in range(7, 12)})

    def test_aggregator_cannot_write_workspace_files(self):
        self.assertNotIn("fs.write", ROLES["aggregator"].tools)

    async def _start_with_roster(self, agents: list[Agent], *,
                                 retention: float | None = None) -> App:
        tmp_dir = tempfile.TemporaryDirectory(
            dir=str(REPO / ".stackflowos" / "tmp"))
        self.addCleanup(tmp_dir.cleanup)
        root = Path(tmp_dir.name)
        cfg = Config.load(root=root, state_dir=root / "state")
        if retention is not None:
            cfg.agents.roster_retention_days = retention
        state_file = cfg.paths.state_dir / "state" / "agents.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps({
            "agents": [agent.to_dict() for agent in agents],
            "counters": {}, "queue": {},
        }), "utf-8")
        app = App(cfg)
        await app.start()
        self.addAsyncCleanup(app.stop)
        return app

    async def test_start_prunes_old_terminal_agents_only(self):
        now = int(time.time() * 1000)
        day = 86_400_000
        old_done = Agent(id="agent-coder-1", role="coder", project_id="p-1",
                         status="done", last_seen=now - 8 * day)
        recent_done = Agent(id="agent-coder-2", role="coder", project_id="p-1",
                            status="done", last_seen=now - day)
        old_working = Agent(id="agent-coder-3", role="coder", project_id="p-1",
                            status="working", unit_id="coder.9",
                            last_seen=now - 30 * day)
        app = await self._start_with_roster(
            [old_done, recent_done, old_working])
        remaining = {agent.id: agent for agent in app.supervisor.list()}
        # Old terminal history is pruned on boot; recent history and
        # non-terminal rows survive (the latter is reconciled to dead).
        self.assertNotIn(old_done.id, remaining)
        self.assertIn(recent_done.id, remaining)
        self.assertIn(old_working.id, remaining)
        self.assertEqual(remaining[old_working.id].status, "dead")
        self.assertEqual(app._roster_retention_days(), 7.0)

    async def test_start_roster_retention_zero_disables_pruning(self):
        now = int(time.time() * 1000)
        old_done = Agent(id="agent-coder-1", role="coder", project_id="p-1",
                         status="done", last_seen=now - 30 * 86_400_000)
        app = await self._start_with_roster([old_done], retention=0)
        self.assertIn(old_done.id,
                      {agent.id for agent in app.supervisor.list()})
        self.assertEqual(app._roster_retention_days(), 0.0)


if __name__ == "__main__":
    unittest.main()
