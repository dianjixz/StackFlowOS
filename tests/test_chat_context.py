"""The dialog must carry recent turns and project/task context into the LLM."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from stackflowos.app import App
from stackflowos.config import Config, default_root

REPO = default_root()


class CaptureProvider:
    name = "scripted"
    model = "scripted"

    def __init__(self) -> None:
        self.calls: list[tuple[list[dict], object]] = []

    async def chat(self, messages, *, tools=None):
        self.calls.append(([dict(item) for item in messages], tools))
        return f"回复{len(self.calls)}"

    async def ping(self):
        return {"ok": True, "provider": self.name, "model": self.model}


class ChatContextTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()
        card = await self.app.create_project("上下文项目", "验证对话上下文",
                                             spawn_lead=False)
        self.project_id = card["id"]
        self.app.projects.add_task(self.project_id, "写上下文测试", "描述",
                                   role="coder")
        self.provider = CaptureProvider()
        self.app.chat.provider = self.provider

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    async def test_second_turn_has_history_and_project_context(self):
        await self.app.chat.send_user("第一句话")
        await self._wait_reply("回复1")
        await self.app.chat.send_user("第二句话")
        await self._wait_reply("回复2")
        self.assertEqual(len(self.provider.calls), 2)
        messages, _tools = self.provider.calls[1]
        self.assertEqual(messages[0]["role"], "system")
        system = messages[0]["content"]
        self.assertIn("上下文项目", system)
        self.assertIn("写上下文测试", system)
        contents = [(m["role"], m["content"]) for m in messages[1:]]
        self.assertIn(("user", "第一句话"), contents)
        self.assertIn(("assistant", "回复1"), contents)
        self.assertEqual(contents[-1], ("user", "第二句话"))

    async def test_long_user_message_appears_once_and_in_full_in_prompt(self):
        # >4000 chars: chat_context clips prompt tail entries to
        # PER_MESSAGE_CHARS, which used to make ``_llm_reply`` append a second
        # copy of the current user message (one clipped + one full).
        long_text = "START" + "长" * 4987 + "END" + "字" * 5
        self.assertEqual(len(long_text), 5000)
        await self.app.chat.send_user(long_text)
        await self._wait_reply("回复1")

        self.assertEqual(len(self.provider.calls), 1)
        messages, _tools = self.provider.calls[0]
        user_messages = [m for m in messages[1:] if m["role"] == "user"]
        self.assertEqual(len(user_messages), 1)
        # Prefer the complete original over the clipped copy.
        self.assertEqual(user_messages[0]["content"], long_text)
        blob = json.dumps(messages[1:], ensure_ascii=False)
        self.assertEqual(blob.count(long_text), 1)
        self.assertEqual(blob.count("START"), 1)
        self.assertEqual(blob.count("END"), 1)

    async def _wait_reply(self, expected: str, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            history = self.app.chat.history(10)
            if history and history[-1]["role"] == "assistant" \
                    and history[-1]["text"] == expected:
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"assistant did not reply {expected!r}")


if __name__ == "__main__":
    unittest.main()
