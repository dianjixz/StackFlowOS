"""Main conversation: one turn at a time, and the Stop button really stops it.

The web console used to accept a second ``POST /api/chat`` while a reply was
still streaming: two ``_reply`` tasks emitted deltas with different message ids
into the same stream bubble and raced over the same tools.  The UI now blocks
sends while busy and offers Stop; the service enforces the same single-turn rule
and ``POST /api/chat/cancel`` persists the partial answer plus a stopped note so
a refresh never looks like a lost turn.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from stackflowos.ai.types import LLMResult, Usage
from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.errors import Conflict

REPO = default_root()


class _SlowProvider:
    name = "slow"
    model = "slow-1"

    def __init__(self) -> None:
        self.calls = 0
        self.release = asyncio.Event()

    async def chat_with_tools(self, messages, *, tools=None, tool_choice=None,
                              role=None, project_id=None, on_delta=None,
                              stream=None):
        self.calls += 1
        if on_delta is not None:
            await on_delta({"type": "reasoning", "text": "先想一想。"})
            await on_delta({"type": "text", "text": "已收到，正在处理。"})
        await self.release.wait()
        return LLMResult(text="已收到，正在处理。", usage=Usage(3, 2, 5),
                         model=self.model, provider=self.name)

    async def ping(self):
        return {"ok": True, "provider": self.name}


class ChatCancelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        base = REPO / ".stackflowos" / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="chat-cancel-", dir=str(base))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()
        self.provider = _SlowProvider()
        self.app.chat.provider = self.provider

    async def asyncTearDown(self) -> None:
        await self.app.stop()
        self._tmp.cleanup()

    async def _wait_for(self, predicate, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.02)
        raise AssertionError(f"condition not met: {predicate()}")

    async def test_second_send_is_refused_while_a_reply_is_running(self) -> None:
        await self.app.chat.send_user("第一句话")
        await self._wait_for(lambda: self.app.chat.busy())
        with self.assertRaises(Conflict):
            await self.app.chat.send_user("插队")
        # The rejected message never entered the transcript.
        users = [m for m in self.app.chat.history(10) if m["role"] == "user"]
        self.assertEqual([m["text"] for m in users], ["第一句话"])

    async def test_cancel_keeps_partial_answer_and_unblocks_the_next_turn(self) -> None:
        await self.app.chat.send_user("慢一点回答")
        await self._wait_for(lambda: self.app.chat.busy())
        await asyncio.sleep(0.1)  # let the partial deltas land

        self.assertTrue(await self.app.chat.cancel())
        await self._wait_for(lambda: not self.app.chat.busy())

        history = self.app.chat.history(10)
        self.assertEqual(history[-1]["role"], "assistant")
        self.assertIn("已收到，正在处理。", history[-1]["text"])
        self.assertIn("已停止本轮回复", history[-1]["text"])
        self.assertIn("先想一想", (history[-1].get("meta") or {}).get("reasoning", ""))

        # The old turn can no longer start a second reply.
        self.assertFalse(await self.app.chat.cancel())
        self.provider.release.set()
        await self.app.chat.send_user("再来一次")
        await self._wait_for(lambda: self.provider.calls == 2)
        await self._wait_for(lambda: not self.app.chat.busy())
        self.assertEqual(self.provider.calls, 2)
        self.assertEqual(self.app.chat.history(10)[-1]["text"], "已收到，正在处理。")

    async def test_app_shutdown_does_not_persist_a_stopped_note(self) -> None:
        await self.app.chat.send_user("关闭时还在回复")
        await self._wait_for(lambda: self.app.chat.busy())
        before = len(self.app.chat.history(10))
        await self.app.stop()
        history = self.app.chat.history(10)
        self.assertEqual(history[-1]["role"], "user")
        self.assertEqual(len(history), before)


if __name__ == "__main__":
    unittest.main()
