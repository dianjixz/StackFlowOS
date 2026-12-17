# A long dialog must keep its thread after the prompt window is full.
#
# The chat used to send the newest 16 messages (1800 chars each) and forget
# everything older, so a session that had established a project id or a pending
# task lost it silently.  These tests pin the replacement: a model-written rolling
# summary plus a budgeted tail, with the full transcript still in chat.json.

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from stackflowos.config import default_root
from stackflowos.session import chat_context as cc
from stackflowos.session.chat import ChatMessage, ChatService, _mid
from stackflowos.util.jsonio import write_json

REPO = default_root()


def _rows(count: int, size: int = 200) -> list[dict]:
    return [{"id": f"m{i}", "role": "user" if i % 2 == 0 else "assistant",
             "text": "x" * size, "ts": i} for i in range(count)]


class ChatSummaryUnitTests(unittest.TestCase):
    def test_fresh_summary_exposes_every_row(self) -> None:
        rows = _rows(20)
        summary = cc.ChatSummary()
        self.assertEqual(len(cc.uncovered(rows, summary)), 20)
        prompt = cc.prompt_messages(rows, summary)
        # Without a summary the prompt is just the budgeted tail: no fake head.
        self.assertFalse(prompt[0]["content"].startswith(cc.SUMMARY_PREFIX))
        self.assertEqual(prompt, cc.tail_messages(rows))

    def test_anchor_removed_by_history_trim_loses_nothing(self) -> None:
        # chat.json trims from the front: an anchor that is already gone means
        # every remaining row is newer, and all of them must stay live.
        rows = _rows(10)
        summary = cc.ChatSummary(text="旧", up_to="trimmed-away")
        self.assertEqual(len(cc.uncovered(rows, summary)), 10)

    def test_prompt_starts_with_summary_then_live_tail(self) -> None:
        rows = _rows(20)
        summary = cc.ChatSummary(text="已完成 A，待办 B", up_to="m9")
        prompt = cc.prompt_messages(rows, summary)
        self.assertEqual(prompt[0]["role"], "user")
        self.assertTrue(prompt[0]["content"].startswith(cc.SUMMARY_PREFIX))
        self.assertIn("已完成 A", prompt[0]["content"])
        self.assertEqual(len(cc.uncovered(rows, summary)), 10)
        self.assertEqual(prompt[1:], cc.tail_messages(rows[10:]))

    def test_promote_advances_anchor_and_keeps_tail_verbatim(self) -> None:
        rows = _rows(20)
        summary = cc.promote(rows, cc.ChatSummary(), "第一段摘要", keep_tail=4)
        self.assertEqual(summary.up_to, "m15")
        self.assertEqual(summary.folded, 16)
        self.assertEqual(summary.text, "第一段摘要")
        self.assertEqual(len(cc.uncovered(rows, summary)), 4)

    def test_promote_merges_instead_of_replacing(self) -> None:
        rows = _rows(20)
        first = cc.promote(rows, cc.ChatSummary(), "第一段摘要", keep_tail=4)
        # Nothing new to fold yet: same object, so the anchor cannot jump.
        self.assertIs(cc.promote(rows, first, "第二段", keep_tail=4), first)
        second = cc.promote(rows + _rows(40)[20:], first, "第二段摘要",
                            keep_tail=4)
        self.assertTrue(second.text.startswith("第一段摘要"))
        self.assertTrue(second.text.endswith("第二段摘要"))
        self.assertEqual(second.up_to, "m35")
        self.assertEqual(second.folded, 36)

    def test_summary_is_capped_and_says_what_it_dropped(self) -> None:
        old = cc.SUMMARY_MAX_CHARS
        try:
            cc.SUMMARY_MAX_CHARS = 200
            merged = cc.merge(cc.ChatSummary(text="A" * 500), "B" * 100)
        finally:
            cc.SUMMARY_MAX_CHARS = old
        self.assertLessEqual(len(merged), 200)
        self.assertIn("省略", merged)
        self.assertTrue(merged.endswith("B" * 10))

    def test_compaction_triggers_on_the_live_part_only(self) -> None:
        rows = _rows(20)
        self.assertTrue(cc.needs_compaction(rows, cc.ChatSummary(),
                                            compact_at=200))
        covered = cc.ChatSummary(text="x", up_to="m17")
        self.assertFalse(cc.needs_compaction(rows, covered, compact_at=200))

    def test_tail_never_drops_the_newest_message(self) -> None:
        tail = cc.tail_messages(_rows(5, size=30000), tail_tokens=100)
        self.assertEqual(len(tail), 1)
        self.assertEqual(tail[0]["content"][:1], "x")

    def test_state_round_trip_and_legacy_files(self) -> None:
        summary = cc.promote(_rows(20), cc.ChatSummary(), "摘要", keep_tail=4)
        raw = json.loads(json.dumps(cc.state_payload(_rows(4), summary)))
        self.assertEqual(cc.ChatSummary.from_state(raw).up_to, "m15")
        self.assertEqual(cc.ChatSummary.from_state(raw).text, "摘要")
        # A chat.json written before this feature has no summary key.
        self.assertEqual(cc.ChatSummary.from_state({"messages": []}).text, "")

    def test_summarizer_prompt_is_bounded(self) -> None:
        request = cc.summarize_request(cc.fold_payload(_rows(20) * 200))
        self.assertEqual(request[0]["role"], "system")
        self.assertLessEqual(len(request[1]["content"]),
                            cc.SUMMARIZER_MAX_CHARS + 400)


class _Events:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict]] = []

    def append(self, kind, payload, source=None):
        self.items.append((kind, dict(payload)))


class _Cfg:
    class llm:
        max_context_tokens = 128000

    class operator:
        max_tool_steps = 12


class _App:
    config = _Cfg()


class _Provider:
    name = "scripted-llm"

    def __init__(self) -> None:
        self.calls: list[list[dict]] = []

    async def chat(self, messages):
        self.calls.append([dict(m) for m in messages])
        return "摘要：项目 p-1 已建立，t-2 阻塞于权限，待办 E3-E5。"


class ChatCompactionServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(
            dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "chat.json"
        self.events = _Events()
        self.provider = _Provider()
        self.service = self._service()

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    def _service(self, path: Path | None = None) -> ChatService:
        return ChatService(object(), self.events, app=_App(),
                           provider=self.provider,
                           state_path=path or self.state)

    def _seed(self, service: ChatService, count: int) -> None:
        for index in range(count):
            service._messages.append(ChatMessage(
                id=_mid(), role="user" if index % 2 == 0 else "assistant",
                text=f"第{index}条 " + "内容" * 400, ts=1000 + index))

    async def test_long_session_folds_old_turns_and_keeps_transcript(self) -> None:
        await self.service.start()
        self._seed(self.service, 60)
        rows = self.service._rows()
        self.assertTrue(cc.needs_compaction(rows, self.service._summary))

        await self.service._maybe_compact()

        summary = self.service._summary
        self.assertTrue(summary.text.startswith("摘要："))
        self.assertEqual(summary.folded, len(rows) - cc.KEEP_TAIL)
        self.assertEqual(summary.up_to,
                         rows[len(rows) - cc.KEEP_TAIL - 1]["id"])
        # The visible transcript is untouched.
        self.assertEqual(len(self.service._messages), len(rows))

        prompt = self.service._prompt_history()
        self.assertTrue(prompt[0]["content"].startswith(cc.SUMMARY_PREFIX))
        self.assertLessEqual(len(prompt), cc.KEEP_TAIL + 1)
        # The summariser call is the first provider request: it carries the
        # compression instruction and the folded turns, not the live prompt.
        self.assertEqual(self.provider.calls[0][0]["role"], "system")
        self.assertIn("压缩", self.provider.calls[0][1]["content"])
        self.assertIn("第0条", self.provider.calls[0][1]["content"])

    async def test_summary_is_persisted_and_reloaded(self) -> None:
        await self.service.start()
        self._seed(self.service, 60)
        await self.service._maybe_compact()
        text = self.state.read_text(encoding="utf-8")
        raw = json.loads(text)
        # v2 keeps only version/active_thread_id/threads: no top-level mirror.
        self.assertEqual(set(raw), {"version", "active_thread_id", "threads"})
        self.assertNotIn("messages", raw)
        self.assertNotIn("summary", raw)
        self.assertEqual(len(raw["threads"]), 1)
        thread = raw["threads"][0]
        self.assertTrue(thread["summary"]["up_to"])
        self.assertEqual(len(thread["messages"]), len(self.service._messages))
        # Compact single-line JSON plus dropped mirror is smaller than the old
        # pretty v2 shape (which duplicated the active transcript/summary).
        self.assertNotIn("\n", text)
        old_shape = json.dumps({
            "version": 2,
            "active_thread_id": raw["active_thread_id"],
            "messages": thread["messages"],
            "summary": thread["summary"],
            "threads": raw["threads"],
        }, ensure_ascii=False, indent=2)
        self.assertLess(len(text), len(old_shape))

        again = self._service()
        await again.start()
        self.assertEqual(again._summary.text, self.service._summary.text)
        self.assertEqual(again._summary.up_to, self.service._summary.up_to)

    async def test_legacy_state_file_without_summary_still_loads(self) -> None:
        await self.service.start()
        legacy = self.tmp / "legacy.json"
        legacy.write_text(json.dumps({"messages": [
            {"id": "a", "role": "user", "text": "你好", "ts": 1}]}),
            encoding="utf-8")
        restored = self._service(legacy)
        await restored.start()
        self.assertEqual(restored._summary.text, "")
        self.assertEqual(len(restored._messages), 1)

    async def test_legacy_v2_state_with_mirrors_migrates_to_thread_only(self) -> None:
        legacy = self.tmp / "legacy-v2.json"
        legacy.write_text(json.dumps({
            "version": 2,
            "active_thread_id": "th-old",
            "messages": [{"id": "mirror", "role": "user",
                          "text": "镜像消息", "ts": 1}],
            "summary": {"text": "镜像摘要", "up_to": "mirror", "ts": 1,
                        "folded": 1},
            "threads": [{
                "id": "th-old", "title": "旧话题", "title_auto": False,
                "created_at": 100, "updated_at": 200, "archived": False,
                "messages": [
                    {"id": "m1", "role": "user", "text": "真实消息", "ts": 1},
                    {"id": "m2", "role": "assistant", "text": "真实回答", "ts": 2},
                ],
                "summary": {"text": "真实摘要", "up_to": "m1", "ts": 3,
                            "folded": 1},
                "usage": {"prompt": 10, "completion": 5, "total": 15},
            }],
        }, ensure_ascii=False), encoding="utf-8")
        restored = self._service(legacy)
        await restored.start()
        self.assertEqual(restored.active_thread_id, "th-old")
        self.assertEqual([m["text"] for m in restored.history()],
                         ["真实消息", "真实回答"])
        self.assertEqual(restored._summary.text, "真实摘要")
        self.assertEqual(restored._summary.up_to, "m1")
        text = legacy.read_text(encoding="utf-8")
        raw = json.loads(text)
        self.assertEqual(set(raw), {"version", "active_thread_id", "threads"})
        self.assertNotIn("\n", text)
        self.assertEqual(raw["threads"][0]["id"], "th-old")
        self.assertEqual(raw["threads"][0]["summary"]["text"], "真实摘要")
        self.assertEqual([m["text"] for m in raw["threads"][0]["messages"]],
                         ["真实消息", "真实回答"])

    async def test_short_session_does_not_compact(self) -> None:
        await self.service.start()
        self._seed(self.service, 2)
        await self.service._maybe_compact()
        self.assertEqual(self.service._summary.text, "")
        self.assertEqual(self.provider.calls, [])

    async def test_state_reports_summary_numbers(self) -> None:
        await self.service.start()
        self._seed(self.service, 60)
        await self.service._maybe_compact()
        state = self.service.memory_state()
        self.assertEqual(state["summary_folded"],
                         len(self.service._rows()) - cc.KEEP_TAIL)
        self.assertEqual(state["compact_at_tokens"], cc.COMPACT_AT_TOKENS)
        usage = self.service.context_usage()
        # Provider usage is unknown here: the API must say so, never guess.
        self.assertIsNone(usage["context_used"])
        self.assertEqual(usage["source"], "unavailable")
        self.assertEqual(usage["summary_folded"], state["summary_folded"])
        self.assertIn("chat.compacted", [kind for kind, _ in self.events.items])


class JsonWriteTests(unittest.TestCase):
    def test_write_json_default_pretty_and_compact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {"version": 2, "items": [1, 2], "text": "中文"}
            pretty = root / "pretty.json"
            compact = root / "compact.json"
            shorthand = root / "shorthand.json"
            write_json(pretty, payload)
            write_json(compact, payload, compact=True)
            write_json(shorthand, payload, indent=None)

            pretty_text = pretty.read_text("utf-8")
            compact_text = compact.read_text("utf-8")
            self.assertEqual(json.loads(pretty_text), payload)
            self.assertEqual(json.loads(compact_text), payload)
            # Default stays byte-identical to the historical indent=2 output.
            self.assertEqual(
                pretty_text,
                json.dumps(payload, ensure_ascii=False, indent=2))
            self.assertIn("\n  ", pretty_text)
            # compact=True and indent=None both write one-line tight JSON.
            expected = json.dumps(payload, ensure_ascii=False,
                                  separators=(",", ":"))
            self.assertEqual(compact_text, expected)
            self.assertEqual(shorthand.read_text("utf-8"), expected)
            self.assertNotIn("\n", compact_text)
            self.assertLess(len(compact_text), len(pretty_text))


if __name__ == "__main__":
    unittest.main()
