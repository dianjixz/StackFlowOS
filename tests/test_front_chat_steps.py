"""The chat screen must show what the assistant is doing, and stay responsive.

2026-12-02 operator: "我看不到你工作的步骤呀，比如想了什么，用了什么工具" plus
"web 端在你工作时容易无响应".  Two separate gaps:

* the backend emitted ``chat.step`` (tool/args/ok/summary) but nothing in the
  console read it, and the persisted reply carried no ``meta.tools``;
* every ``chat.delta`` token called ``setState`` and re-rendered the whole
  transcript, so a long turn wedged the tab (same failure mode as the pi screen).

These textual guards pin both halves: the store coalesces deltas and folds
``chat.step`` into a live timeline, the screen renders it, and the reply keeps
its steps for the next refresh.
"""

from __future__ import annotations

import unittest

from tests._frontend import SCREENS, SRC, read

CHAT = SCREENS / "chat"


class ChatStepsAndStreamingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = read(SRC / "state" / "store.ts")
        cls.screen = read(CHAT / "index.tsx")
        cls.view = read(CHAT / "MessageView.tsx")
        cls.chat_py = (SRC.parent.parent / "stackflowos" / "session"
                       / "chat.py").read_text("utf-8")

    # -- backend ----------------------------------------------------------
    def test_the_reply_meta_carries_the_steps(self) -> None:
        # Steps live on the per-turn ContextVar now (parallel topics must not
        # share one list); the persisted meta still carries them.
        self.assertIn('meta["tools"] = list(turn.steps)', self.chat_py)
        self.assertIn("turn.steps.append(", self.chat_py)
        self.assertIn("class TurnState:", self.chat_py)
        # A streamed suffix must not skip persistence (the "lost message" bug).
        self.assertNotIn(
            "replaying it would double it.\n            return", self.chat_py)

    # -- store ------------------------------------------------------------
    def test_deltas_are_coalesced(self) -> None:
        self.assertIn("const DELTA_FLUSH_MS", self.store)
        self.assertIn("function queueDelta(", self.store)
        self.assertIn("window.setTimeout(flushDeltas", self.store)
        # chat.delta must go through the queue, not setState per token.
        self.assertIn("queueDelta(String(data.delta),", self.store)

    def test_chat_step_events_feed_a_live_timeline(self) -> None:
        self.assertIn("if (type === 'chat.step')", self.store)
        self.assertIn("chatSteps:", self.store)
        self.assertIn("MAX_CHAT_STEPS", self.store)
        # The durable steps are cleared when the turn's message lands.
        self.assertIn("chatSteps: [],", self.store)

    # -- screen -----------------------------------------------------------
    def test_the_stream_view_renders_the_live_steps(self) -> None:
        self.assertIn("stepsForView", self.screen)
        self.assertIn("steps={stepsForView(chatSteps)}", self.screen)
        self.assertIn("steps?: ToolCall[]", self.view)
        self.assertIn("<ToolCards calls={live} />", self.view)
        # Persisted steps come from the message meta (already rendered).
        self.assertIn("message.meta?.tools", self.view)


if __name__ == "__main__":
    unittest.main()
