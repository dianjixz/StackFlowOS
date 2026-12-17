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
        self.assertIn("api.getChat(200, activeThreadId || undefined)", self.screen)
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


class PatrolNoiseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.work_panel = read(CHAT / "WorkPanel.tsx")
        cls.events_screen = read(SCREENS / "events" / "index.tsx")
        cls.events_model = read(SCREENS / "events" / "model.ts")
        cls.events_keys = read(SRC / "i18n" / "keys" / "events.ts")

    def test_work_panel_filters_patrol_and_lease_heartbeats(self) -> None:
        block = self.work_panel[self.work_panel.index("const EPHEMERAL_EVENTS = new Set(["):]
        block = block[:block.index("]);")]
        for marker in ("'autonomy.patrol.started'", "'autonomy.patrol.completed'",
                       "'lease.renewed'", "'chat.threads'"):
            self.assertIn(marker, block)
        self.assertIn("!EPHEMERAL_EVENTS.has(event.type)", self.work_panel)
        # Existing delta filters stay intact for the Agentry/pi streams.
        self.assertIn("'pi.delta', 'pi.thinking.delta', 'pi.tool.delta'", self.work_panel)

    def test_events_screen_hides_patrol_heartbeats_by_default(self) -> None:
        self.assertIn("const [hidePatrol, setHidePatrol] = useState(true);", self.events_screen)
        self.assertIn("if (!matchesPatrolVisibility(row, hidePatrol)) return false;", self.events_screen)
        self.assertIn("[rows, clearedSeq, hidePatrol, type, project, needle]", self.events_screen)
        self.assertIn("<Switch", self.events_screen)
        self.assertIn("label={t('events.filter.hide_patrol')}", self.events_screen)
        self.assertIn("labelTooltip={t('events.filter.hide_patrol.hint')}", self.events_screen)
        self.assertIn("onClick={() => setHidePatrol(false)}", self.events_screen)
        self.assertIn("events.empty.patrol.title", self.events_screen)
        self.assertIn("events.filter.show_patrol", self.events_screen)
        # Pure helpers describe the patrol heartbeat filter.
        self.assertIn("export const PATROL_EVENT_PREFIX = 'autonomy.patrol.';", self.events_model)
        self.assertIn("export function isPatrolHeartbeat", self.events_model)
        self.assertIn("export function matchesPatrolVisibility", self.events_model)
        self.assertIn("startsWith(PATROL_EVENT_PREFIX)", self.events_model)

    def test_patrol_filter_dictionary_keys_are_bilingual(self) -> None:
        zh, en = split_pair(self.events_keys)
        for key in ("events.filter.hide_patrol", "events.filter.hide_patrol.hint",
                    "events.filter.show_patrol", "events.empty.patrol.title",
                    "events.empty.patrol.text"):
            with self.subTest(key=key):
                self.assertIn(f"'{key}'", zh)
                self.assertIn(f"'{key}'", en)
        self.assertIn("autonomy.patrol.*", zh)
        self.assertIn("autonomy.patrol.*", en)


class ApprovalTimeoutVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = read(SRC / "state" / "store.ts")
        cls.screen = read(SCREENS / "approvals" / "index.tsx")
        cls.types = read(SCREENS / "approvals" / "types.ts")
        cls.keys = read(SRC / "i18n" / "keys" / "approvals.ts")

    def test_store_records_timeouts_and_raises_an_error_toast(self) -> None:
        for marker in (
            "export interface ApprovalTimeout",
            "approvalTimeouts: ApprovalTimeout[];",
            "export function approvalTimeoutFromEvent",
            "export function approvalTimeoutKey",
            "export function mergeApprovalTimeouts",
            "export function applyApprovalTimeouts",
            "export function dismissApprovalTimeouts",
            "MAX_APPROVAL_TIMEOUTS",
            "if (type === 'approval.timeout')",
            "const entry = approvalTimeoutFromEvent(event);",
            "approvalTimeouts: mergeApprovalTimeouts([entry], state.approvalTimeouts)",
            "toast(t('approvals.timeout.toast', {",
            "principal: entry.principal || '—',",
            "capability: entry.capability || '—',",
            "}), 'error', 9000);",
            "scheduleRefresh(300);",
            "dismissedTimeoutKeys",
        ):
            self.assertIn(marker, self.store, f"store timeout handling lost: {marker}")
        # A replayed timeout (same request id) must not duplicate or re-toast.
        self.assertIn("const alreadyKnown = Boolean(entry && key", self.store)
        self.assertIn("if (entry && !alreadyKnown) {", self.store)

    def test_approvals_screen_shows_a_dismissable_timeout_banner(self) -> None:
        for marker in (
            "const selApprovalTimeouts",
            "const timeouts = useStore(selApprovalTimeouts);",
            "if (Array.isArray(record.timeouts)) applyApprovalTimeouts(record.timeouts);",
            "const timeoutColumns: TableColumn<ApprovalTimeoutRow>[]",
            "approvals.timeout.banner.title",
            "approvals.timeout.banner.text",
            "approvals.timeout.col.time",
            "approvals.timeout.col.principal",
            "approvals.timeout.col.capability",
            "approvals.timeout.col.request",
            "approvals.timeout.dismiss",
            "status=\"error\"",
            "isDismissable",
            "dismissLabel={t('approvals.timeout.dismiss')}",
            "onDismiss={() => dismissApprovalTimeouts()}",
            "collapsible={{ defaultIsOpen: true }}",
            "approvalTimeoutKey(row)",
            "fmtDateTime(row.expired_at)",
            "row.principal",
            "row.capability",
            "row.request_id",
        ):
            self.assertIn(marker, self.screen, f"approvals timeout banner lost: {marker}")
        self.assertIn("export type ApprovalTimeoutRow", self.types)
        self.assertIn("ApprovalTimeout", self.types)

    def test_timeout_dictionary_keys_are_bilingual_with_placeholders(self) -> None:
        zh, en = split_pair(self.keys)
        for key in ("approvals.timeout.toast", "approvals.timeout.banner.title",
                    "approvals.timeout.banner.text", "approvals.timeout.col.time",
                    "approvals.timeout.col.principal", "approvals.timeout.col.capability",
                    "approvals.timeout.col.request", "approvals.timeout.dismiss"):
            with self.subTest(key=key):
                self.assertIn(f"'{key}'", zh)
                self.assertIn(f"'{key}'", en)
        for placeholder in ("{principal}", "{capability}"):
            self.assertIn(placeholder, zh)
            self.assertIn(placeholder, en)
        self.assertIn("{n}", zh)
        self.assertIn("{n}", en)


class DeadCodeAndExampleCleanupTests(unittest.TestCase):
    def test_placeholder_component_is_gone(self) -> None:
        self.assertFalse((SRC / "ui" / "Placeholder.tsx").exists())
        for path in sorted(SRC.rglob("*.ts*")):
            self.assertNotIn("Placeholder", read(path), f"{path} still mentions Placeholder")

    def test_shell_run_examples_are_fixed_to_shell_exec(self) -> None:
        rule_dialog = read(SCREENS / "approvals" / "RuleDialog.tsx")
        keys = read(SRC / "i18n" / "keys" / "approvals.ts")
        self.assertIn('placeholder="fs.write / shell.exec / *"', rule_dialog)
        self.assertIn("fs.write、shell.exec", keys)
        self.assertIn("fs.write or shell.exec", keys)
        self.assertNotIn("shell.run", rule_dialog)
        self.assertNotIn("shell.run", keys)
        for path in sorted(SRC.rglob("*.ts*")):
            self.assertNotIn("shell.run", read(path), f"{path} still advertises shell.run")


if __name__ == "__main__":
    unittest.main()
