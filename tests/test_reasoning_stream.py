"""Reasoning ("thinking") is a side channel: streamed, collapsed, never the answer.

2026-12-02 operator: "接 reasoning_content/thinking delta 进 stream，用可折叠的
次要样式显示."  DeepSeek-style gateways send ``reasoning_content`` in the delta;
the OpenAI-compatible parser used to drop it entirely, so the console could not
show what the model was thinking.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from stackflowos.ai.providers import OpenAICompatibleProvider
from stackflowos.ai.types import LLMResult
from stackflowos.app import App
from stackflowos.config import Config, default_root
from tests._frontend import SCREENS, SRC, read


class ProviderReasoningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = OpenAICompatibleProvider(base_url="http://127.0.0.1:9/v1",
                                                 model="m", api_key="k")

    def test_stream_deltas_carry_reasoning_separately_from_text(self) -> None:
        deltas = self.provider._parse_stream_payload({"choices": [{"delta": {
            "reasoning_content": "先看单元表", "content": None}}]})
        self.assertEqual(deltas, [{"type": "reasoning", "text": "先看单元表"}])
        deltas = self.provider._parse_stream_payload({"choices": [{"delta": {
            "content": "答案"}}]})
        self.assertEqual(deltas, [{"type": "text", "text": "答案"}])

    def test_non_stream_response_keeps_reasoning_out_of_text(self) -> None:
        result = self.provider._parse_response({"choices": [{
            "message": {"content": "答案", "reasoning_content": "想法"},
            "finish_reason": "stop"}], "model": "m"})
        self.assertEqual(result.text, "答案")
        self.assertEqual(result.reasoning, "想法")
        self.assertEqual(result.to_dict()["reasoning"], "想法")


class _ReasoningProvider:
    name = "scripted-native"
    model = "scripted-native"

    async def chat_with_tools(self, messages, tools=None, *, on_delta=None, **kwargs):
        if on_delta is not None:
            await on_delta({"type": "reasoning", "text": "先想一下要不要查。"})
            await on_delta({"type": "text", "text": "答案是 42。"})
        return LLMResult(text="答案是 42。", reasoning="先想一下要不要查。")

    async def ping(self):
        return {"ok": True, "provider": self.name}


class ChatReasoningEndToEndTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            dir=str(default_root() / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    async def test_reasoning_is_streamed_but_never_the_answer(self):
        self.app.chat.provider = _ReasoningProvider()
        await self.app.chat.send_user("四十二是几？")

        deadline = time.monotonic() + 10
        history: list[dict] = []
        while time.monotonic() < deadline:
            history = self.app.chat.history(10)
            if history and history[-1]["role"] == "assistant":
                break
            await asyncio.sleep(0.05)
        self.assertEqual(history[-1]["text"], "答案是 42。")
        self.assertNotIn("先想一下", history[-1]["text"])

        deltas = [record.to_dict()["data"] for record in self.app.eventlog.tail(400)
                  if record.type == "chat.delta"]
        reasoning = "".join(item["delta"] for item in deltas
                            if item.get("role") == "reasoning")
        answer = "".join(item["delta"] for item in deltas
                         if item.get("role") == "assistant")
        self.assertIn("先想一下", reasoning)
        self.assertNotIn("先想一下", answer)
        # A refresh keeps the collapsed block with the message.
        self.assertIn("先想一下", (history[-1].get("meta") or {}).get("reasoning", ""))


class ChatReasoningWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = SRC.parent.parent
        cls.chat_py = (root / "stackflowos" / "session" / "chat.py").read_text("utf-8")
        cls.store = read(SRC / "state" / "store.ts")
        cls.view = read(SCREENS / "chat" / "MessageView.tsx")
        cls.screen = read(SCREENS / "chat" / "index.tsx")
        cls.keys = read(SRC / "i18n" / "keys" / "chat.ts")

    def test_the_reply_forwards_reasoning_as_its_own_role(self) -> None:
        self.assertIn('kind == "reasoning"', self.chat_py)
        self.assertIn('role="reasoning"', self.chat_py)

    def test_the_store_keeps_reasoning_out_of_the_answer_text(self) -> None:
        self.assertIn("reasoning: string;", self.store)
        self.assertIn("reasoningPending", self.store)
        self.assertIn("data.role === 'reasoning' ? 'reasoning' : 'text'", self.store)
        # Coalesced with the same flush window, not a render per token.
        self.assertIn("const reasoning = reasoningPending;", self.store)

    def test_the_stream_view_renders_a_collapsible_block(self) -> None:
        self.assertIn("Collapsible", self.view)
        self.assertIn("defaultIsOpen={false}", self.view)
        self.assertIn("chat.thinking.title", self.view)
        self.assertIn("reasoning={stream.reasoning}", self.screen)
        # Persisted reasoning renders through the same collapsed block.
        self.assertIn("message.meta as Record<string, unknown>", self.view)
        self.assertIn("<ThinkingBlock text={reasoning} />", self.view)
        # Both languages, or the block is blank for one of them.
        for key in ("chat.thinking.title", "chat.thinking.chars"):
            self.assertEqual(self.keys.count(f"'{key}'"), 2, f"{key} not translated")


if __name__ == "__main__":
    unittest.main()
