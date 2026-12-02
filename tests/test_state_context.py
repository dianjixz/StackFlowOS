"""The assistant's context card uses provider measurements, never estimates."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from stackflowos.ai.types import LLMResult, Usage
from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.session.chat import ChatMessage

REPO = default_root()


class Provider:
    name = "context-test"
    model = "context-test"

    def __init__(self, usage: Usage) -> None:
        self.usage = usage
        self.calls = 0

    async def chat_with_tools(self, messages, tools=None, **kwargs):
        self.calls += 1
        return LLMResult(text="ok", usage=self.usage)

    async def ping(self):
        return {"ok": True}


class StateContextTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    async def test_provider_usage_and_turn_count_are_exposed(self):
        self.app.config.llm.max_context_tokens = 200_000
        provider = Provider(Usage(12_345, 678, 13_023, reported=True))
        self.app.chat.provider = provider

        await self.app.chat._append(ChatMessage(
            id="u1", role="user", text="first", ts=1))
        await self.app.chat._llm_reply("first")
        await self.app.chat._append(ChatMessage(
            id="u2", role="user", text="second", ts=2))
        await self.app.chat._llm_reply("second")
        context = self.app.snapshot()["context"]
        self.assertEqual(context["source"], "provider")
        self.assertEqual(context["context_used"], 13_023)
        self.assertEqual(context["context_limit"], 200_000)
        self.assertEqual(context["turn"], 2)
        self.assertEqual(context["prompt_tokens"], 12_345)
        self.assertEqual(context["completion_tokens"], 678)

    async def test_estimator_only_usage_is_reported_as_unavailable(self):
        self.app.chat.provider = Provider(
            Usage(500, 100, 600, reported=False))
        await self.app.chat._append(ChatMessage(
            id="u1", role="user", text="measure this", ts=1))
        await self.app.chat._llm_reply("measure this")

        context = self.app.snapshot()["context"]
        self.assertEqual(context["source"], "unavailable")
        self.assertIsNone(context["context_used"])
        self.assertIsNone(context["prompt_tokens"])
        self.assertIsNone(context["completion_tokens"])
        self.assertEqual(context["turn"], 1)

    async def test_usage_payload_marks_itself_as_provider_reported(self):
        usage = Usage.from_dict({
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
        })
        self.assertTrue(usage.reported)
        self.assertFalse(Usage.from_dict({}).reported)


if __name__ == "__main__":
    unittest.main()
