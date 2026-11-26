"""Regression tests for chat routing and honest tool summaries.

2026-11-26 operator report: "给StackFlowOS项目下达任务，改造它…" was answered
with the canned status card because the text also contained 状态摘要; the next
"？" died with ``ValueError: invalid literal for int()``.  These tests pin the
two behaviours: instructions reach the model, lookups stay cheap, and the
status card tells the truth about blocked/stalled projects.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.session.chat import _clip

REPO = default_root()

#: The exact shape of the message that was swallowed: a long brief-style quote
#: that happens to contain 状态, followed by an instruction.
LONG_INSTRUCTION = (
    "你前面说：每次醒来都得靠读状态摘要把自己拼起来，那个摘要很别扭。"
    "那你给StackFlowOS项目下达任务，改造它，达到你觉得舒服的情况"
)


class ScriptedProvider:
    name = "scripted"
    model = "scripted"

    def __init__(self, reply: str = "收到，我按你说的做。") -> None:
        self.reply = reply
        self.calls: list[list[dict]] = []

    async def chat(self, messages, *, tools=None):
        self.calls.append(messages)
        return self.reply

    async def ping(self):
        return {"ok": True, "provider": self.name, "model": self.model}


class ChatRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    def test_instruction_with_status_word_is_not_a_lookup(self):
        self.assertEqual(self.app.chat._detect_intent(LONG_INSTRUCTION), "chat")
        # Short, action-free messages still get the cheap deterministic answer.
        self.assertEqual(self.app.chat._detect_intent("现在的进度怎么样"), "status")
        self.assertEqual(self.app.chat._detect_intent("状态"), "status")
        self.assertEqual(self.app.chat._detect_intent("项目列表"), "projects")

    async def test_instruction_reaches_the_model(self):
        provider = ScriptedProvider()
        self.app.chat.provider = provider
        answer = await self.app.chat._compose(LONG_INSTRUCTION)
        self.assertEqual(answer, "收到，我按你说的做。")
        self.assertEqual(len(provider.calls), 1)
        # The live project/task context must still be in the prompt.
        self.assertIn("实时状态", provider.calls[0][0]["content"])

    async def test_status_text_surfaces_blocked_and_stalled_project(self):
        card = await self.app.create_project("停滞项目", "验证状态摘要",
                                             spawn_lead=False)
        task = self.app.projects.add_task(card["id"], "卡住的任务",
                                          "模型 400", role="reviewer")
        self.app.projects.task_update(task.id, {"status": "blocked"})
        text = self.app.chat._status_text()
        self.assertIn("阻塞 1", text)
        self.assertIn("停着", text)
        self.assertIn("卡住的任务", text)

    def test_unmapped_tool_result_is_not_a_fake_success(self):
        text = self.app.chat._explain_tool_result("custom.tool", {"a": 1})
        self.assertNotIn("操作完成", text)
        self.assertIn("custom.tool", text)

    def test_clip_cuts_at_a_sentence_boundary(self):
        text = "这是第一句比较长的结论。" + "后面还有很多很多内容" * 10
        self.assertEqual(_clip(text, 20), "这是第一句比较长的结论。…")
        self.assertEqual(_clip("短", 20), "短")


if __name__ == "__main__":
    unittest.main()
