"""``task.create`` must survive the priority words models actually emit.

The catalogue documents ``priority: integer``; the assistant still sent
``"high"`` and the operator layer crashed inside ``int()``.  Coerce the known
words, reject the rest with a BAD_REQUEST the chat can relay (never a
ValueError traceback).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from stackflowos.app import App
from stackflowos.config import Config, default_root

REPO = default_root()


class PriorityCoercionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()
        self.project = await self.app.create_project(
            "优先级", "验证 priority 容错", spawn_lead=False)

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    async def _create(self, priority):
        return await self.app.operator_tool("task.create", {
            "project_id": self.project["id"],
            "title": f"任务-{priority}",
            "priority": priority,
        })

    async def test_high_word_becomes_2(self):
        result = await self._create("high")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["priority"], 2)

    async def test_urgent_and_numeric_string(self):
        urgent = await self._create("urgent")
        self.assertEqual(urgent["data"]["priority"], 3)
        numeric = await self._create("1")
        self.assertEqual(numeric["data"]["priority"], 1)

    async def test_unknown_word_is_a_clean_bad_request(self):
        result = await self._create("banana")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "BAD_REQUEST")
        self.assertNotIn("ValueError", result["error"])
        self.assertIn("priority", result["error"])

    async def test_task_update_coerces_priority_word(self):
        created = await self._create(0)
        result = await self.app.operator_tool("task.update", {
            "task_id": created["data"]["id"],
            "patch": {"priority": "urgent"},
        })
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["priority"], 3)


if __name__ == "__main__":
    unittest.main()
