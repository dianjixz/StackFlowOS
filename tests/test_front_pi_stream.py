"""Guardrails for the pi screen's live-stream rendering.

2026-12-02 operator report: "pi agent 运行对话时，stackflowos 的网页会崩溃".
Measured with a headless-Chrome flood probe (60 SSE deltas/s, a real 1.2 MB
thread): the old build raised React "Maximum update depth exceeded" repeatedly
and the tab stopped answering (`requestAnimationFrame` never returned).  The
cause was per-delta state writes re-rendering the whole conversation.

These tests pin the two structural fixes so a future refactor cannot silently
restore the crash:

* deltas are coalesced (one flush per window, never one render per delta);
* the settled conversation is memoised, so a streamed delta only re-renders the
  draft subtree and not thousands of finished messages.

They read the TypeScript sources the same way `tests/_frontend.py` does; the
Python suite never runs the React tree.
"""

from __future__ import annotations

import re
import unittest

from tests._frontend import SCREENS, read

PI = SCREENS / "pi"


class PiStreamRenderingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.hook = read(PI / "usePiSession.ts")
        cls.screen = read(PI / "index.tsx")

    def test_live_deltas_are_coalesced_not_folded_per_event(self) -> None:
        # The fold must go through a buffered flush with a window + burst cap,
        # otherwise every pi.delta re-renders the entire screen.
        self.assertRegex(self.hook, r"const DELTA_FLUSH_MS\s*=\s*\d+")
        self.assertRegex(self.hook, r"const MAX_PENDING_EVENTS\s*=\s*\d+")
        self.assertIn("pending.current.push(...fresh)", self.hook)
        self.assertIn("consumePiEvents(", self.hook)
        self.assertIn("events, projectId, eventCursor.current", self.hook)
        self.assertNotIn("seen.current = new Set()", self.hook)
        self.assertIn("window.setTimeout", self.hook)
        self.assertIn("window.clearTimeout", self.hook)

    def test_set_draft_is_only_written_by_the_flush(self) -> None:
        # One setDraft for the batch, inside flush(); the event effect must not
        # call it per event as well.
        calls = [m.start() for m in re.finditer(r"setDraft\(", self.hook)]
        self.assertTrue(calls, "the hook no longer folds deltas at all")
        flush_body = self.hook.split("const flush = useCallback", 1)[-1]
        flush_body = flush_body.split("const ", 2)[1] if "const " in flush_body else flush_body
        self.assertIn("setDraft(", flush_body.split("}, [", 1)[0])
        # A settle must flush immediately so the final message is never delayed
        # by the coalescing window.
        self.assertIn("if (settled || pending.current.length >= MAX_PENDING_EVENTS)", self.hook)
        self.assertIn("coreRefresher.current?.schedule();", self.hook)
        self.assertIn("SETTLE_REFRESH_MS", self.hook)
        self.assertNotIn("void refresh()", self.hook.split(
            "if (batch.some((event) => event.type === 'pi.settled'))", 1
        )[1].split("}, [", 1)[0])

    def test_finished_messages_are_memoised(self) -> None:
        self.assertRegex(self.screen, r"const MessageRow = memo\(")
        self.assertIn("[pi.messages]", self.screen)
        self.assertIn("{history}", self.screen)
        # The render path must use the memoised elements, not a fresh map().
        self.assertNotIn(
            "{pi.messages.map((message) => <MessageRow", self.screen,
            "rendering messages inline defeats the memo and restores the crash")

    def test_draft_text_is_bounded_before_rendering(self) -> None:
        # A pathological streamed message must not be handed to Markdown raw.
        self.assertRegex(self.screen, r"clip\(pi\.draft\.text, \d+\)")


if __name__ == "__main__":
    unittest.main()
