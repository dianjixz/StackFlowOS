"""Conversation topics in the main chat (frontend wiring).

The header topic menu can create, switch, rename, archive/restore and delete
topics.  The store keeps one visible transcript: events carry ``thread_id`` so
a background topic's deltas/messages never leak into the active one, switching
replaces (not merges) the transcript, and per-topic drafts survive a switch.
"""

from __future__ import annotations

import unittest

from tests._frontend import SRC, read, split_pair

ROOT = SRC.parent.parent
CHAT = SRC / "screens" / "chat"


class ChatTopicsFrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = read(SRC / "state" / "store.ts")
        cls.client = read(SRC / "api" / "client.ts")
        cls.screen = read(CHAT / "index.tsx")
        cls.keys = read(SRC / "i18n" / "keys" / "chat.ts")
        cls.api_py = (ROOT / "stackflowos" / "web" / "api.py").read_text("utf-8")
        cls.chat_py = (ROOT / "stackflowos" / "session" / "chat.py").read_text("utf-8")

    def test_store_tracks_topics_and_switches_cleanly(self) -> None:
        self.assertIn("export interface ChatThread", self.store)
        self.assertIn("chatThreads: ChatThread[];", self.store)
        self.assertIn("chatActiveThreadId: string | null;", self.store)
        self.assertIn("if (type === 'chat.threads')", self.store)
        self.assertIn("chatThreads: threads,", self.store)
        self.assertIn("chatActiveThreadId: nextActive,", self.store)
        # A switch replaces the transcript and drops stale stream state.
        self.assertIn("const switched = Boolean(state.loaded && state.chatActiveThreadId", self.store)
        self.assertIn("chat: switched", self.store)
        self.assertIn("discardPendingDeltas()", self.store)
        self.assertIn("if (switched) scheduleRefresh(0);", self.store)
        # Events are scoped to the active topic.
        self.assertIn("const forActive = !eventThread || !state.chatActiveThreadId", self.store)
        self.assertIn("if (!forActive) {", self.store)

    def test_client_exposes_topic_endpoints(self) -> None:
        for call in ("getChatThreads", "createChatThread", "activateChatThread",
                     "updateChatThread", "deleteChatThread"):
            self.assertIn(call, self.client, f"api client lost {call}")
        self.assertIn("thread_id: threadId || ''", self.client)
        self.assertIn("/api/chat/threads/", self.client)
        for route in ("/api/chat/threads", "/api/chat/threads/([^/]+)/activate"):
            self.assertIn(route, self.api_py)
        for marker in ("def create_thread", "def activate_thread",
                       "def rename_thread", "def set_thread_archived",
                       "def delete_thread", "def thread_cards"):
            self.assertIn(marker, self.chat_py)

    def test_header_menu_offers_topic_actions(self) -> None:
        self.assertIn("const topicMenu = (", self.screen)
        self.assertIn("<DropdownMenu", self.screen)
        self.assertIn("DropdownMenuItem", self.screen)
        self.assertIn("chat.threads.new", self.screen)
        self.assertIn("chat.threads.rename", self.screen)
        self.assertIn("chat.threads.archive", self.screen)
        self.assertIn("chat.threads.restore", self.screen)
        self.assertIn("chat.threads.delete", self.screen)
        self.assertIn("chat.threads.current", self.screen)
        self.assertIn("chat.threads.archived_section", self.screen)
        self.assertIn("api.createChatThread()", self.screen)
        self.assertIn("api.activateChatThread(id)", self.screen)
        self.assertIn("api.updateChatThread(activeThreadId, { title: value })", self.screen)
        self.assertIn("api.deleteChatThread(activeThreadId)", self.screen)

    def test_rename_dialog_archive_banner_and_delete_confirm(self) -> None:
        self.assertIn("<Dialog", self.screen)
        self.assertIn("chat.threads.rename.empty", self.screen)
        self.assertIn("chat.threads.rename.label", self.screen)
        self.assertIn("chat.threads.archived_banner", self.screen)
        self.assertIn("chat.threads.delete.confirm", self.screen)
        self.assertIn("chat.threads.delete.text", self.screen)
        self.assertIn("<AlertDialog", self.screen)

    def test_drafts_and_busy_state_are_per_topic(self) -> None:
        self.assertIn("const draftKey = activeThreadId || 'active';", self.screen)
        self.assertIn("const draft = drafts[draftKey] ?? '';", self.screen)
        self.assertIn("setDraftFor(key, '')", self.screen)
        self.assertIn("api.sendChat(value, threadId)", self.screen)
        self.assertIn("api.cancelChat(activeThreadId || undefined)", self.screen)
        self.assertIn("Boolean(activeThread?.busy)", self.screen)
        self.assertIn("api.getChat(1, activeThreadId || undefined)", self.screen)

    def test_topic_dictionary_keys_are_bilingual_and_used(self) -> None:
        zh, en = split_pair(self.keys)
        for key in ("chat.threads.untitled", "chat.threads.new", "chat.threads.current",
                    "chat.threads.messages", "chat.threads.busy",
                    "chat.threads.archived_section", "chat.threads.rename",
                    "chat.threads.rename.title", "chat.threads.rename.hint",
                    "chat.threads.rename.label", "chat.threads.rename.placeholder",
                    "chat.threads.rename.empty", "chat.threads.archive",
                    "chat.threads.restore", "chat.threads.delete",
                    "chat.threads.delete.title", "chat.threads.delete.text",
                    "chat.threads.delete.confirm", "chat.threads.archived_banner"):
            with self.subTest(key=key):
                self.assertIn(f"'{key}'", zh)
                self.assertIn(f"'{key}'", en)
                # Either literal t('key') in the screen or a dynamic template
                # (messages uses {n}, but is still passed literally).
                self.assertIn(key, self.screen)

    def test_backend_reply_events_are_topic_scoped(self) -> None:
        for marker in ('"thread_id": thread_id', '"thread_id": thread.id',
                       '"thread_id": (turn.thread_id if turn is not None',
                       '_TURN_STATE', 'self._emit_threads()',
                       '"chat.threads"'):
            self.assertIn(marker, self.chat_py)


if __name__ == "__main__":
    unittest.main()
