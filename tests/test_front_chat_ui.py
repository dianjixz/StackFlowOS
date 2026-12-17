"""Conversation screen UX: thinking block, composer and responsiveness.

Operator follow-up (2026-12-17): the conversation still felt broken in three
ways — messy thinking display, a misplaced/incomplete input box, and freezes
while the assistant was replying.  These guards pin the fixes:

* thinking trigger labels never wrap/shrink; expanded hint flips to "collapse";
  streaming renders thinking -> tools -> answer in the same order as the saved
  message; rows are memoized and token deltas no longer churn the event ticker;
* main chat has Stop, refuses concurrent sends (service + UI), reports busy
  after a reload and preserves text typed mid-reply; Agent/pi chat drop the
  340px context panel below 1180px so the composer is not squeezed to ~300px.
"""

from __future__ import annotations

import unittest

from tests._frontend import SCREENS, SRC, read, split_pair

ROOT = SRC.parent.parent
CHAT = SCREENS / "chat"
AGENTS = SCREENS / "agents"
PI = SCREENS / "pi"


class ThinkingDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.view = read(CHAT / "MessageView.tsx")
        cls.css = read(SRC / "app.css")
        cls.keys = read(SRC / "i18n" / "keys" / "chat.ts")

    def test_long_preview_cannot_squeeze_the_labels(self) -> None:
        for marker in ("sfo-thinking-trigger", "sfo-thinking-label",
                       "sfo-thinking-preview"):
            self.assertIn(marker, self.view)
            self.assertIn(f".{marker}", self.css)
        self.assertIn("flex: 0 0 auto;", self.css)
        self.assertIn("flex: 1 1 0;", self.css)
        self.assertIn("text-overflow: ellipsis;", self.css)
        self.assertIn("white-space: nowrap;", self.css)

    def test_expanded_hint_says_collapse(self) -> None:
        self.assertIn("onOpenChange", self.view)
        self.assertIn("chat.thinking.chars_open", self.view)
        self.assertIn("defaultIsOpen={false}", self.view)
        zh, en = split_pair(self.keys)
        self.assertIn("'chat.thinking.chars_open'", zh)
        self.assertIn("'chat.thinking.chars_open'", en)

    def test_streaming_order_matches_the_saved_message(self) -> None:
        # Saved: thinking -> tools -> bubble.  Streaming used to put tools first.
        saved = self.view.index("<ThinkingBlock text={reasoning} />")
        saved_tools = self.view.index("<ToolCards calls={tools} />")
        self.assertLess(saved, saved_tools)
        stream_block = self.view[self.view.index("export function StreamView"):]
        live_think = stream_block.index("<ThinkingBlock text={thinking} isLive />")
        live_tools = stream_block.index("<ToolCards calls={live} />")
        live_bubble = stream_block.index("<ChatMessageBubble")
        self.assertLess(live_think, live_tools)
        self.assertLess(live_tools, live_bubble)

    def test_rows_are_memoized(self) -> None:
        self.assertIn("memo, useState", self.view)
        self.assertIn("export const MessageView = memo(function MessageView", self.view)

    def test_pi_uses_the_same_collapsible_thinking_block(self) -> None:
        pi = read(PI / "index.tsx")
        self.assertIn("function PiThinking({ text }: { text: string })", pi)
        self.assertIn("defaultIsOpen={false}", pi)
        self.assertIn("sfo-thinking-trigger", pi)
        self.assertIn("pi.thinking.chars_open", pi)
        # Separated from the answer bubble, matching the main conversation.
        saved = pi.index("<PiThinking text={message.thinking} />")
        tools = pi.index("<ToolGroup tools={message.tools} />")
        bubble = pi.index("<ChatMessageBubble", tools)
        self.assertLess(saved, tools)
        self.assertLess(tools, bubble)
        self.assertNotIn("maxLines={6}", pi)


class FreezeAndStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = read(SRC / "state" / "store.ts")
        cls.agent_hook = read(AGENTS / "useAgentChat.ts")
        cls.agent_view = read(AGENTS / "ChatView.tsx")
        cls.work_panel = read(CHAT / "WorkPanel.tsx")

    def test_token_deltas_do_not_rebuild_the_event_ticker(self) -> None:
        block = self.store[self.store.index("if (type === 'chat.delta')"):
                           self.store.index("if (type === 'chat.step')")]
        self.assertNotIn("events:", block)
        self.assertIn("queueDelta(String(data.delta),", block)
        self.assertIn("setState({ lastSeq: seq || state.lastSeq });", block)
        typing_block = self.store[self.store.index("if (type === 'chat.typing')"):
                                  self.store.index("setState({ events: dedupeEvents([...state.events, event]), lastSeq: seq || state.lastSeq });\n  if (STRUCTURAL")]
        self.assertNotIn("events:", typing_block)
        self.assertIn("lastSeq: seq || state.lastSeq", typing_block)

    def test_agent_chat_batches_deltas_and_memoizes_rows(self) -> None:
        self.assertIn("const DELTA_FLUSH_MS = 60;", self.agent_hook)
        self.assertIn("const MAX_PENDING_EVENTS = 240;", self.agent_hook)
        self.assertIn("const flushPending = useCallback(", self.agent_hook)
        self.assertIn("pendingRef.current.push(...related);", self.agent_hook)
        self.assertIn("data.busy === false", self.agent_hook)
        self.assertIn("const MessageRow = memo(function MessageRow", self.agent_view)

    def test_work_panel_ignores_delta_events(self) -> None:
        self.assertIn("const selRecentEvents", self.work_panel)
        self.assertIn("sameEventList", self.work_panel)
        self.assertIn("'pi.delta', 'pi.thinking.delta', 'pi.tool.delta'", self.work_panel)
        self.assertIn("useStore(selRecentEvents, sameEventList)", self.work_panel)


class StopAndBusyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.screen = read(CHAT / "index.tsx")
        cls.client = read(SRC / "api" / "client.ts")
        cls.chat_py = (ROOT / "stackflowos" / "session" / "chat.py").read_text("utf-8")
        cls.api_py = (ROOT / "stackflowos" / "web" / "api.py").read_text("utf-8")
        cls.keys = read(SRC / "i18n" / "keys" / "chat.ts")

    def test_main_chat_offers_stop_and_blocks_double_send(self) -> None:
        self.assertIn("cancelChat", self.client)
        self.assertIn("onStop={() => { void stop(); }}", self.screen)
        self.assertIn("isStopShown={busy}", self.screen)
        self.assertIn("isStreaming={busy}", self.screen)
        self.assertIn("if (!value || busy) return;", self.screen)
        self.assertIn("pendingSince", self.screen)
        self.assertIn("api.getChat(1, activeThreadId || undefined)", self.screen)
        self.assertIn("chat.placeholder_busy", self.screen)
        # Enter during a reply must put the typed text back, not drop it.
        self.assertIn("window.setTimeout(() => setDraftFor(draftKey, value), 0);", self.screen)
        zh, en = split_pair(self.keys)
        self.assertIn("'chat.placeholder_busy'", zh)
        self.assertIn("'chat.placeholder_busy'", en)

    def test_service_enforces_one_turn_and_cancel(self) -> None:
        self.assertIn("def busy(self, thread_id: Any = None) -> bool:", self.chat_py)
        self.assertIn("async def cancel(self, thread_id: Any = None) -> bool:", self.chat_py)
        self.assertIn("raise Conflict(", self.chat_py)
        self.assertIn("已停止本轮回复", self.chat_py)
        self.assertIn("except asyncio.CancelledError:", self.chat_py)
        self.assertIn('r("POST", r"/api/chat/cancel", self.chat_cancel)', self.api_py)
        self.assertIn("async def chat_cancel", self.api_py)
        self.assertIn('"busy": busy_value', self.api_py)

    def test_agent_chat_keeps_typed_text_when_busy(self) -> None:
        view = read(AGENTS / "ChatView.tsx")
        self.assertIn("window.setTimeout(() => setComposerValue(text), 0);", view)

    def test_long_history_is_windowed_for_first_paint(self) -> None:
        self.assertIn("const MESSAGE_WINDOW = 30;", self.screen)
        self.assertIn("messages.slice(-visibleCount)", self.screen)
        self.assertIn("scrollToTopAction", self.screen)
        self.assertIn("chat.load_older", self.screen)
        zh, en = split_pair(self.keys)
        self.assertIn("'chat.load_older'", zh)
        self.assertIn("'chat.load_older'", en)


class ResponsiveLayoutTests(unittest.TestCase):
    def test_agent_and_pi_hide_the_context_panel_on_narrow_screens(self) -> None:
        agent = read(AGENTS / "ChatView.tsx")
        pi = read(PI / "index.tsx")
        for name, source in (("agents", agent), ("pi", pi)):
            with self.subTest(screen=name):
                self.assertIn("useMediaQuery('(min-width: 1180px)')", source)
                self.assertIn("end={isWide ? (", source)
                self.assertIn(") : undefined}", source)
                self.assertIn("LayoutPanel width={340}", source)
        main = read(CHAT / "index.tsx")
        self.assertIn("useMediaQuery('(min-width: 1180px)')", main)
        self.assertIn("end={isWide ? (", main)


if __name__ == "__main__":
    unittest.main()
