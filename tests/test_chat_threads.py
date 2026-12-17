"""Multiple conversation topics in the main chat.

Operator: "那增加这个功能，让我能开启多个话题会话".  A topic owns its own
messages, rolling summary and usage; the active topic is persisted; one turn per
topic may run at once (different topics may reply in parallel), and every chat
event carries ``thread_id`` so a background topic cannot leak into the one on
screen.  The legacy single-thread ``chat.json`` migrates into one fixed-title
topic; v2 no longer mirrors the active topic's ``messages``/``summary`` at the
top level (old files that still carry those mirrors are read and migrated).
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from stackflowos.ai.types import LLMResult, Usage
from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.errors import BadRequest, Conflict, NotFound
from stackflowos.session import chat as chat_module
from stackflowos.session.chat import (AUTO_TITLE_CHARS, _clip,
                                      _thread_from_state)
from stackflowos.web.server import WebServer

REPO = default_root()


class _ScriptedProvider:
    name = "scripted"
    model = "scripted-1"

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.entered: dict[str, asyncio.Event] = {}

    def gate(self, text: str) -> asyncio.Event:
        self.gates[text] = asyncio.Event()
        return self.gates[text]

    def entered_event(self, text: str) -> asyncio.Event:
        self.entered[text] = asyncio.Event()
        return self.entered[text]

    @staticmethod
    def _last_user(messages) -> str:
        for item in reversed(messages or []):
            if item.get("role") == "user":
                return str(item.get("content") or "")
        return ""

    async def chat_with_tools(self, messages, *, tools=None, tool_choice=None,
                              role=None, project_id=None, on_delta=None,
                              stream=None):
        text = self._last_user(messages)
        self.calls.append({"text": text,
                           "messages": [dict(item) for item in messages]})
        if on_delta is not None:
            await on_delta({"type": "reasoning", "text": f"想一想：{text}"})
            await on_delta({"type": "text", "text": f"回复：{text}"})
        seen = self.entered.get(text)
        if seen is not None:
            seen.set()
        gate = self.gates.get(text)
        if gate is not None:
            await gate.wait()
        return LLMResult(text=f"回复：{text}",
                         reasoning=f"想一想：{text}",
                         usage=Usage(11, 7, 18, reported=True),
                         model=self.model, provider=self.name)

    async def ping(self):
        return {"ok": True, "provider": self.name}


class ChatThreadServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        base = REPO / ".stackflowos" / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="chat-threads-",
                                                dir=str(base))
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "state"
        self.chat_path = self.state / "state" / "chat.json"
        self.app: App | None = None
        self.provider = _ScriptedProvider()

    async def asyncTearDown(self) -> None:
        if self.app is not None:
            await self.app.stop()
        self._tmp.cleanup()

    async def _boot(self, *, legacy: dict | None = None,
                    raw_state: str | None = None) -> App:
        if raw_state is not None:
            self.chat_path.parent.mkdir(parents=True, exist_ok=True)
            self.chat_path.write_text(raw_state, encoding="utf-8")
        elif legacy is not None:
            self.chat_path.parent.mkdir(parents=True, exist_ok=True)
            self.chat_path.write_text(
                json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        self.app = App(Config.load(root=self.tmp, state_dir=self.state))
        await self.app.start()
        self.app.chat.provider = self.provider
        return self.app

    async def _wait(self, predicate, timeout: float = 8.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.02)
        raise AssertionError(f"condition not met in {timeout}s")

    async def _wait_reply(self, thread_id: str, *, count: int = 1) -> list[dict]:
        await self._wait(lambda: not self.app.chat.busy(thread_id)
                         and len([m for m in self.app.chat.history(20, thread_id=thread_id)
                                  if m["role"] == "assistant"]) >= count)
        return self.app.chat.history(20, thread_id=thread_id)

    async def test_legacy_file_migrates_into_one_history_topic(self) -> None:
        legacy = {
            "messages": [
                {"id": "m1", "role": "user", "text": "旧问题", "ts": 1},
                {"id": "m2", "role": "assistant", "text": "旧回答", "ts": 2},
            ],
            "summary": {"text": "旧摘要", "up_to": "m1", "ts": 3, "folded": 1},
        }
        app = await self._boot(legacy=legacy)
        chat = app.chat
        state = chat.threads_state()
        self.assertEqual(len(state["threads"]), 1)
        topic = state["threads"][0]
        self.assertEqual(topic["id"], "th-default")
        self.assertEqual(state["active_thread_id"], "th-default")
        self.assertEqual(topic["title"], "历史对话")
        self.assertEqual(topic["message_count"], 2)
        self.assertTrue(topic["active"])
        self.assertEqual([m["text"] for m in chat.history()], ["旧问题", "旧回答"])
        self.assertEqual(chat.context_usage()["summary_chars"], len("旧摘要"))
        # Persisted in v2 form: messages/summary live only on the thread, no
        # top-level mirror, and the file is compact single-line JSON.
        text = self.chat_path.read_text("utf-8")
        raw = json.loads(text)
        self.assertEqual(set(raw), {"version", "active_thread_id", "threads"})
        self.assertEqual(raw["version"], 2)
        self.assertEqual(raw["active_thread_id"], "th-default")
        self.assertNotIn("messages", raw)
        self.assertNotIn("summary", raw)
        self.assertEqual([t["id"] for t in raw["threads"]], ["th-default"])
        topic_raw = raw["threads"][0]
        self.assertEqual([m["text"] for m in topic_raw["messages"]],
                         ["旧问题", "旧回答"])
        self.assertEqual(topic_raw["summary"]["text"], "旧摘要")
        self.assertNotIn("\n", text)
        old_shape = json.dumps({
            "version": 2,
            "active_thread_id": "th-default",
            "messages": legacy["messages"],
            "summary": legacy["summary"],
            "threads": raw["threads"],
        }, ensure_ascii=False, indent=2)
        self.assertLess(len(text), len(old_shape))

    async def test_create_switch_rename_and_auto_title(self) -> None:
        app = await self._boot()
        chat = app.chat
        default_id = chat.active_thread_id
        self.assertEqual(chat.history()[-1]["role"], "assistant")  # welcome

        created = chat.create_thread()
        self.assertEqual(chat.active_thread_id, created.id)
        self.assertNotEqual(created.id, default_id)
        self.assertEqual(chat.history(), [])
        self.assertEqual(len(chat.threads_state()["threads"]), 2)

        await chat.send_user("甲话题第一问", thread_id=created.id)
        await self._wait_reply(created.id)
        card = chat.thread_card(created.id)
        self.assertEqual(card["title"], "甲话题第一问")
        self.assertFalse(card["title_auto"])
        self.assertEqual(card["message_count"], 2)
        self.assertEqual(card["user_turns"], 1)

        chat.activate_thread(default_id)
        self.assertEqual(chat.active_thread_id, default_id)
        self.assertEqual(chat.history()[-1]["text"],
                         "我是 StackFlowOS 的系统助手。可以让我创建项目、查看进度、"
                         "处理审批，或者直接问「现在在跑什么」。")

        chat.rename_thread(created.id, "运行环境排查")
        self.assertEqual(chat.thread_card(created.id)["title"], "运行环境排查")
        with self.assertRaises(BadRequest):
            chat.rename_thread(created.id, "   ")
        with self.assertRaises(NotFound):
            chat.activate_thread("th-missing")

    async def test_new_topic_titles_only_from_first_user_message(self) -> None:
        app = await self._boot()
        chat = app.chat
        topic = chat.create_thread()
        self.assertEqual(chat.thread_card(topic.id)["title"], "")
        await chat.send_user("第一句话的内容", thread_id=topic.id)
        await self._wait_reply(topic.id)
        self.assertEqual(chat.thread_card(topic.id)["title"], "第一句话的内容")
        await chat.send_user("第二句话不应改标题", thread_id=topic.id)
        await self._wait_reply(topic.id, count=2)
        self.assertEqual(chat.thread_card(topic.id)["title"], "第一句话的内容")

        named = chat.create_thread("手工标题")
        self.assertEqual(chat.thread_card(named.id)["title"], "手工标题")
        await chat.send_user("消息不会覆盖手工标题", thread_id=named.id)
        await self._wait_reply(named.id)
        self.assertEqual(chat.thread_card(named.id)["title"], "手工标题")

    async def test_archive_is_read_only_and_restorable(self) -> None:
        app = await self._boot()
        chat = app.chat
        default_id = chat.active_thread_id
        topic = chat.create_thread()
        await chat.send_user("乙话题的问题", thread_id=topic.id)
        await self._wait_reply(topic.id)

        chat.set_thread_archived(topic.id, True)
        self.assertTrue(chat.thread_card(topic.id)["archived"])
        self.assertNotEqual(chat.active_thread_id, topic.id)
        with self.assertRaises(Conflict):
            await chat.send_user("归档后不能发", thread_id=topic.id)

        chat.set_thread_archived(topic.id, False)
        chat.activate_thread(topic.id)
        await chat.send_user("恢复后可以发", thread_id=topic.id)
        await self._wait_reply(topic.id, count=2)
        self.assertFalse(chat.thread_card(topic.id)["archived"])

    async def test_archiving_active_when_all_other_topics_are_archived_opens_new(
            self) -> None:
        # Regression: ``_pick_active_thread`` used to treat archived topics as
        # candidates, so archiving the last live topic while the others were
        # already archived made an archived topic active and un-sendable.
        app = await self._boot()
        chat = app.chat
        a_id = chat.active_thread_id
        b = chat.create_thread()

        chat.set_thread_archived(b.id, True)
        self.assertEqual(chat.active_thread_id, a_id)
        chat.set_thread_archived(a_id, True)

        fresh_id = chat.active_thread_id
        self.assertNotIn(fresh_id, (a_id, b.id))
        fresh = chat.thread_card(fresh_id)
        self.assertFalse(fresh["archived"])
        self.assertEqual(fresh["message_count"], 0)
        self.assertEqual(chat.history(), [])
        # The fallback topic is live and writable.
        await chat.send_user("新话题能发", thread_id=fresh_id)
        history = await self._wait_reply(fresh_id)
        self.assertEqual([m["text"] for m in history],
                         ["新话题能发", "回复：新话题能发"])
        self.assertEqual(chat.thread_card(fresh_id)["title"], "新话题能发")
        cards = {card["id"]: card for card in chat.thread_cards()}
        self.assertTrue(cards[a_id]["archived"])
        self.assertTrue(cards[b.id]["archived"])
        self.assertFalse(cards[fresh_id]["archived"])

    async def test_delete_switches_active_and_busy_topic_cannot_be_deleted(self) -> None:
        app = await self._boot()
        chat = app.chat
        default_id = chat.active_thread_id
        topic = chat.create_thread()
        self.provider.gate("正在回复的话题")
        await chat.send_user("正在回复的话题", thread_id=topic.id)
        await self._wait(lambda: chat.busy(topic.id))
        with self.assertRaises(Conflict):
            chat.delete_thread(topic.id)
        self.assertTrue(await chat.cancel(topic.id))
        await self._wait(lambda: not chat.busy(topic.id))
        chat.delete_thread(topic.id)
        self.assertEqual(chat.active_thread_id, default_id)
        self.assertEqual([t["id"] for t in chat.threads_state()["threads"]],
                         [default_id])

        # Deleting the last topic leaves a fresh empty topic to type into.
        chat.delete_thread(default_id)
        state = chat.threads_state()
        self.assertEqual(len(state["threads"]), 1)
        self.assertEqual(state["active_thread_id"], state["threads"][0]["id"])
        self.assertEqual(chat.history(), [])

    async def test_max_threads_cap_and_soft_fallback(self) -> None:
        app = await self._boot()
        chat = app.chat
        self.assertEqual(chat_module.MAX_THREADS, 100)
        topic = chat.create_thread("第二个话题")
        self.assertEqual(len(chat.threads_state()["threads"]), 2)

        with mock.patch.object(chat_module, "MAX_THREADS", 2):
            with self.assertRaises(Conflict) as caught:
                chat.create_thread("超限话题")
            self.assertEqual(caught.exception.code, "CONFLICT")
            self.assertIn("上限", caught.exception.message)
            self.assertEqual(len(chat.threads_state()["threads"]), 2)

            # Archived topics still count toward the total cap.
            chat.set_thread_archived(topic.id, True)
            with self.assertRaises(Conflict):
                chat.create_thread("归档后仍超限")

            # The automatic fallback is a soft-cap exception: archiving the
            # last live topic still leaves a fresh writable topic.
            default_id = chat.active_thread_id
            chat.set_thread_archived(default_id, True)
            fresh_id = chat.active_thread_id
            self.assertNotIn(fresh_id, (topic.id, default_id))
            self.assertFalse(chat.thread_card(fresh_id)["archived"])
            self.assertEqual(len(chat.threads_state()["threads"]), 3)
        await chat.send_user("软上限兜底可发送", thread_id=fresh_id)
        await self._wait_reply(fresh_id)
        self.assertEqual(chat.thread_card(fresh_id)["title"], "软上限兜底可发送")

    async def test_two_topics_reply_in_parallel_without_crossing(self) -> None:
        app = await self._boot()
        chat = app.chat
        a = chat.active_thread_id
        b = chat.create_thread().id
        gate_a = self.provider.gate("甲话题的问题")
        gate_b = self.provider.gate("乙话题的问题")
        entered_a = self.provider.entered_event("甲话题的问题")
        entered_b = self.provider.entered_event("乙话题的问题")

        await chat.send_user("甲话题的问题", thread_id=a)
        await asyncio.wait_for(entered_a.wait(), 5)
        await chat.send_user("乙话题的问题", thread_id=b)
        await asyncio.wait_for(entered_b.wait(), 5)
        self.assertTrue(chat.busy(a))
        self.assertTrue(chat.busy(b))
        with self.assertRaises(Conflict):
            await chat.send_user("甲话题抢跑", thread_id=a)

        # Cancelling B leaves A running; their transcripts and titles stay apart.
        self.assertTrue(await chat.cancel(b))
        await self._wait(lambda: not chat.busy(b))
        gate_a.set()
        await self._wait_reply(a)
        # The migrated default topic keeps its fixed title; the new one is
        # auto-titled from its first message.
        self.assertEqual(chat.thread_card(a)["title"], "历史对话")
        self.assertEqual(chat.thread_card(b)["title"], "乙话题的问题")
        a_assistants = [m["text"] for m in chat.history(10, thread_id=a)
                        if m["role"] == "assistant"]
        self.assertEqual(a_assistants[-1], "回复：甲话题的问题")
        self.assertNotIn("回复：乙话题的问题", a_assistants)
        b_last = chat.history(10, thread_id=b)[-1]
        self.assertEqual(b_last["role"], "assistant")
        self.assertIn("已停止本轮回复", b_last["text"])

        # The native/legacy prompt for A only carried A's user turn.
        a_calls = [call for call in self.provider.calls
                   if "甲话题的问题" in call["text"]]
        self.assertTrue(a_calls)
        prompt_text = json.dumps(a_calls[-1]["messages"], ensure_ascii=False)
        self.assertIn("甲话题的问题", prompt_text)
        self.assertNotIn("乙话题的问题", prompt_text)

        # Event stream is scoped by topic.
        deltas = [record.data for record in app.eventlog.tail(800)
                  if record.type == "chat.delta"]
        self.assertTrue(any(d.get("thread_id") == a for d in deltas))
        self.assertTrue(any(d.get("thread_id") == b for d in deltas))
        messages = [record.data for record in app.eventlog.tail(800)
                    if record.type == "chat.message"]
        self.assertTrue(all("thread_id" in m for m in messages))
        thread_events = [record.data for record in app.eventlog.tail(800)
                         if record.type == "chat.threads"]
        self.assertTrue(thread_events)
        self.assertIn("threads", thread_events[-1])
        self.assertIn("active_thread_id", thread_events[-1])

    async def test_state_persists_topics_active_title_usage_and_summary(self) -> None:
        app = await self._boot()
        chat = app.chat
        topic = chat.create_thread()
        await chat.send_user("持久化的问题", thread_id=topic.id)
        await self._wait_reply(topic.id)
        self.assertEqual(chat.context_usage(topic.id)["context_used"], 18)
        self.assertEqual(chat.context_usage(chat.active_thread_id)["context_used"], 18)
        other = chat.create_thread("另一个话题")
        self.assertNotEqual(chat.context_usage(other.id)["source"], "provider")
        chat.activate_thread(topic.id)

        # Restart from the same state dir.
        await app.stop()
        self.app = App(Config.load(root=self.tmp, state_dir=self.state))
        await self.app.start()
        again = self.app.chat
        state = again.threads_state()
        self.assertEqual(state["active_thread_id"], topic.id)
        self.assertEqual([t["title"] for t in state["threads"]],
                         ["另一个话题", "持久化的问题", "历史对话"])
        self.assertEqual([m["text"] for m in again.history(10, thread_id=topic.id)],
                         ["持久化的问题", "回复：持久化的问题"])
        self.assertEqual(again.context_usage(topic.id)["context_used"], 18)
        self.assertEqual(again.context_usage(other.id)["source"], "unavailable")

    async def test_legacy_v2_state_with_top_level_mirrors_is_migrated(self) -> None:
        legacy = {
            "version": 2,
            "active_thread_id": "th-a",
            # Old v2 mirrored the active topic at the top level.  It must be
            # ignored in favour of the thread row, then dropped on next save.
            "messages": [{"id": "mirror", "role": "user",
                          "text": "镜像消息", "ts": 1}],
            "summary": {"text": "镜像摘要", "up_to": "mirror", "ts": 1,
                        "folded": 1},
            "threads": [{
                "id": "th-a", "title": "话题 A", "title_auto": False,
                "created_at": 10, "updated_at": 20, "archived": False,
                "messages": [
                    {"id": "a1", "role": "user", "text": "话题 A 的消息", "ts": 2},
                    {"id": "a2", "role": "assistant", "text": "话题 A 的回答",
                     "ts": 3},
                ],
                "summary": {"text": "话题 A 的摘要", "up_to": "a1", "ts": 4,
                            "folded": 1},
                "usage": {"prompt": 5, "completion": 3, "total": 8},
            }],
        }
        app = await self._boot(legacy=legacy)
        chat = app.chat
        self.assertEqual(chat.active_thread_id, "th-a")
        self.assertEqual([m["text"] for m in chat.history()],
                         ["话题 A 的消息", "话题 A 的回答"])
        self.assertNotIn("镜像消息", [m["text"] for m in chat.history()])
        self.assertEqual(chat.context_usage()["summary_chars"],
                         len("话题 A 的摘要"))
        self.assertEqual(chat.context_usage()["context_used"], 8)

        text = self.chat_path.read_text("utf-8")
        raw = json.loads(text)
        self.assertEqual(set(raw), {"version", "active_thread_id", "threads"})
        self.assertNotIn("messages", raw)
        self.assertNotIn("summary", raw)
        self.assertNotIn("\n", text)
        self.assertEqual(raw["threads"][0]["summary"]["text"], "话题 A 的摘要")

    async def test_bad_thread_rows_are_skipped_and_good_topics_kept(self) -> None:
        state = {
            "version": 2,
            "active_thread_id": "th-good",
            "threads": [
                {"id": "th-good", "title": "好话题",
                 "messages": [{"id": "g1", "role": "user",
                               "text": "保留", "ts": 5}],
                 "summary": {"text": "", "up_to": "", "ts": 0, "folded": 0},
                 "usage": {}},
                # Duplicate id: the first loaded row wins and the rest is
                # skipped with a warning.
                {"id": "th-good", "title": "重复话题",
                 "messages": [{"id": "dup", "role": "user",
                               "text": "重复", "ts": 6}]},
                {"id": "th-bad-messages", "title": "坏消息",
                 "messages": "not-a-list"},
                {"id": "th-bad-title", "title": ["bad"]},
                {"id": ["not", "an", "id"], "messages": []},
                "not a row",
                {"id": "th-bad-usage", "messages": [],
                 "usage": {"total": "many"}},
                {"id": "th-bad-summary", "messages": [], "summary": "oops"},
                {"id": "th-bad-ts", "title": "坏时间戳",
                 "created_at": "oops", "updated_at": {},
                 "messages": [
                     {"id": "b1", "role": "user",
                      "text": "时间戳坏了也要保留", "ts": "bad"},
                     {"id": "b2", "role": "assistant", "text": "回答", "ts": None},
                     "junk message",
                     {"id": {"x": 1}, "role": "user", "text": "坏 id 消息"},
                 ]},
            ],
        }
        with self.assertLogs("sfo.chat", level="WARNING") as captured:
            app = await self._boot(legacy=state)
        self.assertGreaterEqual(
            sum("skipping invalid chat topic row" in line
                for line in captured.output), 6)
        self.assertTrue(any("skipping duplicate chat topic id th-good" in line
                            for line in captured.output), captured.output)

        chat = app.chat
        cards = {card["id"]: card for card in chat.thread_cards()}
        self.assertEqual(set(cards), {"th-good", "th-bad-ts"})
        self.assertEqual(chat.active_thread_id, "th-good")
        self.assertEqual([m["text"] for m in chat.history(10, thread_id="th-good")],
                         ["保留"])
        # Bad timestamps fall back safely: the topic and its good messages
        # survive, while malformed message rows are skipped.
        self.assertEqual(
            [m["text"] for m in chat.history(10, thread_id="th-bad-ts")],
            ["时间戳坏了也要保留", "回答"])
        self.assertGreater(cards["th-bad-ts"]["created_at"], 0)
        self.assertGreaterEqual(cards["th-bad-ts"]["updated_at"],
                                cards["th-bad-ts"]["created_at"])
        raw = json.loads(self.chat_path.read_text("utf-8"))
        self.assertEqual({t["id"] for t in raw["threads"]},
                         {"th-good", "th-bad-ts"})

    async def test_corrupt_state_file_is_quarantined_and_hub_starts(self) -> None:
        broken = ('{"version": 2, "active_thread_id": "th-x", '
                  '"threads": [{"id": "th-x", "messages": [')
        with self.assertLogs("sfo.chat", level="WARNING") as captured:
            app = await self._boot(raw_state=broken)
        self.assertTrue(any("corrupt" in line and "moved to" in line
                            for line in captured.output), captured.output)
        chat = app.chat
        state = chat.threads_state()
        self.assertEqual(len(state["threads"]), 1)
        self.assertEqual(state["threads"][0]["id"], "th-default")
        self.assertEqual(state["active_thread_id"], "th-default")
        backups = sorted(self.chat_path.parent.glob("chat.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text("utf-8"), broken)
        # The fresh default topic is usable and the new state is valid v2 JSON.
        await chat.send_user("坏文件后还能发", thread_id="th-default")
        history = await self._wait_reply("th-default")
        self.assertEqual([m["text"] for m in history][-2:],
                         ["坏文件后还能发", "回复：坏文件后还能发"])
        raw = json.loads(self.chat_path.read_text("utf-8"))
        self.assertEqual(set(raw), {"version", "active_thread_id", "threads"})
        self.assertEqual(raw["active_thread_id"], "th-default")

    async def test_auto_title_from_first_message_is_strictly_bounded(self) -> None:
        app = await self._boot()
        chat = app.chat
        topic = chat.create_thread()
        await chat.send_user("长" * 50, thread_id=topic.id)
        await self._wait_reply(topic.id)
        title = chat.thread_card(topic.id)["title"]
        self.assertEqual(len(title), AUTO_TITLE_CHARS)
        self.assertEqual(title, "长" * 27 + "…")

        punctuated = chat.create_thread()
        await chat.send_user("第一句话。第二句话。第三句话。第四句话。"
                             "第五句话。第六句话。", thread_id=punctuated.id)
        await self._wait_reply(punctuated.id)
        p_title = chat.thread_card(punctuated.id)["title"]
        self.assertLessEqual(len(p_title), AUTO_TITLE_CHARS)
        self.assertEqual(p_title, "第一句话。第二句话。第三句话。"
                                  "第四句话。第五句话。…")
        self.assertTrue(p_title.endswith("…"))


class AutoTitleClipTests(unittest.TestCase):
    def test_clip_budget_includes_the_ellipsis(self) -> None:
        # AUTO_TITLE_CHARS is a total budget including the trailing ellipsis.
        self.assertEqual(AUTO_TITLE_CHARS, 28)
        no_punct = _clip("长" * 50, AUTO_TITLE_CHARS)
        self.assertEqual(no_punct, "长" * 27 + "…")
        self.assertEqual(len(no_punct), AUTO_TITLE_CHARS)
        self.assertEqual(len(_clip("a" * 100, AUTO_TITLE_CHARS)),
                         AUTO_TITLE_CHARS)
        # Existing sentence-boundary behaviour is preserved when it fits.
        text = "这是第一句比较长的结论。" + "后面还有很多很多内容" * 10
        self.assertEqual(_clip(text, 20), "这是第一句比较长的结论。…")
        # Punctuation right at the budget edge must not push past the limit.
        edge = _clip("x" * 26 + "。" + "y" * 20, 28)
        self.assertEqual(edge, "x" * 26 + "。…")
        self.assertEqual(len(edge), 28)


class ThreadStateParsingTests(unittest.TestCase):
    def test_thread_from_state_falls_back_on_bad_ints_and_skips_bad_rows(self) -> None:
        # Bad timestamps fall back safely instead of raising ``ValueError``.
        thread = _thread_from_state({
            "id": "th-x", "title": "好话题",
            "created_at": "oops", "updated_at": {},
            "messages": [], "summary": {},
        })
        self.assertIsNotNone(thread)
        assert thread is not None
        self.assertEqual(thread.id, "th-x")
        self.assertGreater(thread.created_at, 0)
        self.assertGreaterEqual(thread.updated_at, thread.created_at)
        # Structurally broken rows are skipped instead of crashing the caller.
        self.assertIsNone(_thread_from_state(None))
        self.assertIsNone(_thread_from_state("junk"))
        self.assertIsNone(_thread_from_state({"id": "", "messages": []}))
        self.assertIsNone(_thread_from_state({"id": 12, "messages": []}))
        self.assertIsNone(_thread_from_state({"id": "th-x", "messages": "bad"}))
        self.assertIsNone(_thread_from_state({"id": "th-x", "usage": "bad"}))


class ChatThreadHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        base = REPO / ".stackflowos" / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="chat-threads-http-",
                                                dir=str(base))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()
        self.app.chat.provider = _ScriptedProvider()
        self.server = WebServer(self.app, host="127.0.0.1", port=0,
                                assets_dir=REPO / "stackflowos" / "webassets")
        self.url = await self.server.start()

    async def asyncTearDown(self) -> None:
        await self.server.stop()
        await self.app.stop()
        self._tmp.cleanup()

    async def request(self, path: str, method: str = "GET",
                      data: dict | None = None) -> tuple[int, object]:
        def call():
            req = urllib.request.Request(self.url + path, method=method)
            req.add_header("Authorization",
                           f"Bearer {self.server.launch_token}")
            if method not in ("GET", "HEAD"):
                req.add_header("X-SFO-Request", "1")
            body = None
            if data is not None:
                req.add_header("Content-Type", "application/json")
                body = json.dumps(data).encode()
            try:
                with urllib.request.urlopen(req, body, timeout=10) as resp:
                    return resp.status, json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read() or b"{}")

        return await asyncio.to_thread(call)

    async def _wait_reply(self, thread_id: str, timeout: float = 8.0) -> list[dict]:
        deadline = time.monotonic() + timeout
        last: list[dict] = []
        while time.monotonic() < deadline:
            _status, payload = await self.request(
                f"/api/chat?thread_id={thread_id}&limit=20")
            last = payload["data"]["messages"]
            if (not payload["data"]["busy"] and last
                    and last[-1]["role"] == "assistant"):
                return last
            await asyncio.sleep(0.05)
        raise AssertionError(f"no reply for {thread_id}: {last}")

    async def test_topic_endpoints_and_scoped_chat(self) -> None:
        status, payload = await self.request("/api/state")
        self.assertEqual(status, 200)
        data = payload["data"]
        default_id = data["chat_active_thread_id"]
        self.assertEqual([t["id"] for t in data["chat_threads"]], [default_id])

        status, payload = await self.request("/api/chat/threads", "POST",
                                             {"title": ""})
        self.assertEqual(status, 201, payload)
        topic = payload["data"]["thread"]
        topic_id = topic["id"]
        self.assertNotEqual(topic_id, default_id)
        self.assertEqual(payload["data"]["active_thread_id"], topic_id)

        status, payload = await self.request("/api/chat", "POST", {
            "text": "通过接口发的话题", "thread_id": topic_id})
        self.assertEqual(status, 202, payload)
        self.assertEqual(payload["data"]["thread"]["id"], topic_id)
        messages = await self._wait_reply(topic_id)
        self.assertEqual([m["text"] for m in messages],
                         ["通过接口发的话题", "回复：通过接口发的话题"])

        # The other topic is independent, and the title was auto-filled.
        _status, payload = await self.request(
            f"/api/chat?thread_id={default_id}&limit=20")
        self.assertTrue(all(m["text"] != "通过接口发的话题"
                            for m in payload["data"]["messages"]))
        _status, payload = await self.request("/api/chat/threads")
        cards = {t["id"]: t for t in payload["data"]["threads"]}
        self.assertEqual(cards[topic_id]["title"], "通过接口发的话题")
        self.assertTrue(cards[topic_id]["active"])

        # Rename, archive (active moves), restore, activate.
        status, payload = await self.request(
            f"/api/chat/threads/{topic_id}", "PATCH", {"title": "接口话题"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["thread"]["title"], "接口话题")
        status, payload = await self.request(
            f"/api/chat/threads/{topic_id}", "PATCH", {"archived": True})
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["data"]["thread"]["archived"])
        self.assertEqual(payload["data"]["active_thread_id"], default_id)
        status, payload = await self.request(
            f"/api/chat/threads/{topic_id}", "PATCH", {"archived": False})
        self.assertEqual(status, 200, payload)
        status, payload = await self.request(
            f"/api/chat/threads/{topic_id}/activate", "POST", {})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["active_thread_id"], topic_id)
        status, _payload = await self.request("/api/state")
        self.assertEqual(_payload["data"]["chat_active_thread_id"], topic_id)
        self.assertEqual(_payload["data"]["chat"][-1]["text"],
                         "回复：通过接口发的话题")

        # Delete a non-active topic; then delete the active one (falls back).
        status, payload = await self.request(
            f"/api/chat/threads/{default_id}", "DELETE", {})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["deleted"], default_id)
        self.assertEqual([t["id"] for t in payload["data"]["threads"]], [topic_id])
        status, payload = await self.request(
            f"/api/chat/threads/{topic_id}", "DELETE", {})
        self.assertEqual(status, 200, payload)
        self.assertEqual(len(payload["data"]["threads"]), 1)
        self.assertNotEqual(payload["data"]["deleted"], payload["data"]["active_thread_id"])

        # Unknown topic ids are 404s, not silent fallbacks to the active one.
        status, _payload = await self.request(
            "/api/chat?thread_id=th-missing")
        self.assertEqual(status, 404)
        status, _payload = await self.request(
            "/api/chat/threads/th-missing/activate", "POST", {})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
