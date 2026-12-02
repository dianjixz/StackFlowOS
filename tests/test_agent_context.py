"""Durable agent context on SQLite: persist, budget, compact, resume.

2026-12-02 operator: "让 stackflowos 的 agent 要有上下文管理呀。引入 sqlite3 来做
数据库，包括 agents 的上下文管理".  The worker kept its whole conversation in
``LLMBrain._history`` (process memory only) and its only management was dropping
old messages: a restart lost every step, and nothing was summarised.

These tests pin the store (append-only rows, summary-based compaction, budget on
load) and the brain wiring (messages persisted, history restored on a new
process, compaction triggered by the budget).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from stackflowos.agents.brain import AgentView
from stackflowos.agents.context import AgentContextStore
from stackflowos.ai.llm import LLMBrain

REPO = Path(__file__).resolve().parent.parent


class ScriptedProvider:
    """Answers tool calls from a script; a separate reply for summaries."""

    name = "scripted"
    model = "scripted"

    def __init__(self, actions: list | None = None,
                 summary: str = "摘要：已完成 A，未完成 B。") -> None:
        self.actions = list(actions or [])
        self.summary = summary
        self.calls: list[list[dict]] = []

    async def chat_with_tools(self, messages, tools=None, **kwargs):
        from stackflowos.ai.types import LLMResult

        self.calls.append([dict(item) for item in messages])
        system = str((messages[0] or {}).get("content") or "")
        if "上下文压缩器" in system:
            return LLMResult(text=self.summary)
        action = self.actions.pop(0) if self.actions else '{"finish": {"summary": "done"}}'
        return LLMResult(text=action)

    async def ping(self):
        return {"ok": True, "provider": self.name}


class AgentContextStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.path = Path(self._tmp.name) / "agent-context.db"
        self.store = AgentContextStore(self.path, max_tokens=400,
                                       compact_at=0.5, keep_tail=2)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _fill(self, scope: str = "agent-1", n: int = 8, size: int = 160) -> None:
        for index in range(n):
            self.store.append(scope, {"role": "assistant",
                                      "content": f"{index}:" + "x" * size})

    def test_round_trip_and_order(self) -> None:
        self._fill(n=3)
        messages = self.store.load("agent-1")
        self.assertEqual(len(messages), 3)
        self.assertTrue(messages[0]["content"].startswith("0:"))
        self.assertTrue(messages[-1]["content"].startswith("2:"))
        self.assertEqual(self.store.load("nobody"), [])

    def test_scopes_are_isolated(self) -> None:
        self.store.append("agent-1", {"role": "user", "content": "one"})
        self.store.append("agent-2", {"role": "user", "content": "two"})
        self.assertEqual(self.store.stats("agent-1").messages, 1)
        self.assertEqual(self.store.stats("agent-2").messages, 1)
        self.assertEqual(self.store.load("agent-1")[0]["content"], "one")

    def test_load_respects_the_token_budget_keeping_the_newest(self) -> None:
        self._fill(n=8)
        loaded = self.store.load("agent-1", max_tokens=200)
        self.assertLess(len(loaded), 8)
        # The newest message is always present.
        self.assertTrue(loaded[-1]["content"].startswith("7:"))

    def test_compaction_folds_old_turns_and_keeps_them_for_audit(self) -> None:
        self._fill(n=8)
        self.assertTrue(self.store.needs_compaction("agent-1"))
        before = self.store.tokens("agent-1")

        result = self.store.compact("agent-1", lambda msgs: f"折叠 {len(msgs)} 条")
        self.assertIsNotNone(result)
        self.assertEqual(result["folded"], 6)          # 8 - keep_tail(2)
        self.assertLess(self.store.tokens("agent-1"), before)
        self.assertFalse(self.store.needs_compaction("agent-1"))

        loaded = self.store.load("agent-1")
        self.assertTrue(loaded[0]["content"].startswith("早前进度摘要：折叠 6 条"))
        self.assertEqual(len(loaded), 3)               # summary + 2 kept
        # Append-only: the folded rows are still readable for audits.
        self.assertEqual(self.store.stats("agent-1").messages, 8)
        self.assertEqual(self.store.stats("agent-1").summaries, 1)

    def test_second_compaction_chains_the_summary(self) -> None:
        self._fill(n=6)
        self.store.compact("agent-1", lambda msgs: "第一段")
        self._fill(n=4, size=120)                      # labels restart at 0
        second = self.store.compact("agent-1", lambda msgs: "第二段")
        self.assertIsNotNone(second)
        self.assertIn("第一段", second["summary"])
        self.assertIn("第二段", second["summary"])
        loaded = self.store.load("agent-1")
        self.assertIn("第二段", loaded[0]["content"])

    def test_compaction_is_a_no_op_without_enough_live_turns(self) -> None:
        self._fill(n=2)
        self.assertIsNone(self.store.compact("agent-1", lambda msgs: "x"))

    def test_summarizer_failure_leaves_the_history_untouched(self) -> None:
        self._fill(n=8)
        before = self.store.load("agent-1")

        def boom(_messages):
            raise RuntimeError("provider down")

        self.assertIsNone(self.store.compact("agent-1", boom))
        self.assertEqual(self.store.load("agent-1"), before)

    def test_context_survives_a_new_process(self) -> None:
        self._fill(n=3)
        self.store.close()
        reopened = AgentContextStore(self.path)
        try:
            messages = reopened.load("agent-1")
            self.assertEqual(len(messages), 3)
            self.assertTrue(messages[0]["content"].startswith("0:"))
        finally:
            reopened.close()
        self.store = AgentContextStore(self.path)   # for tearDown

    def test_stats_and_health(self) -> None:
        self._fill(n=2)
        stats = self.store.stats("agent-1").to_dict()
        self.assertEqual(stats["messages"], 2)
        self.assertGreater(stats["tokens"], 0)
        self.assertTrue(self.store.health()["ok"])


class LLMBrainContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.path = Path(self._tmp.name) / "agent-context.db"
        self.store = AgentContextStore(self.path, max_tokens=2000)
        self.scope = "agent-coder-9"

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    @staticmethod
    def view() -> AgentView:
        return AgentView(
            agent=SimpleNamespace(id="agent-coder-9", role="coder", task_id="t-1"),
            project={"id": "p-1", "name": "Demo", "goal": "目标", "status": "active"},
            task={"id": "t-1", "title": "实现", "description": "写代码",
                  "status": "doing", "artifacts": []},
            step=1, workspace="/tmp/ws")

    async def test_every_message_is_persisted(self) -> None:
        provider = ScriptedProvider(['{"tool": "fs.list", "args": {"path": "."}}',
                                     '{"finish": {"summary": "ok"}}'])
        brain = LLMBrain(provider, "coder", context_store=self.store,
                         context_scope=self.scope)
        await brain.next_action(self.view())
        brain.observe(SimpleNamespace(tool="fs.list"), SimpleNamespace(
            ok=True, error=None, data={"entries": ["a.py"]}))

        rows = self.store.rows(self.scope)
        self.assertGreaterEqual(len(rows), 3)   # opening + action + observation
        kinds = [row["kind"] for row in rows]
        self.assertEqual(set(kinds), {"message"})
        joined = json.dumps([row["message"] for row in rows], ensure_ascii=False)
        self.assertIn("fs.list", joined)
        self.assertIn("a.py", joined)

    async def test_a_restarted_brain_resumes_the_conversation(self) -> None:
        provider = ScriptedProvider(['{"tool": "fs.list", "args": {}}',
                                     '{"finish": {"summary": "ok"}}'])
        first = LLMBrain(provider, "coder", context_store=self.store,
                         context_scope=self.scope)
        await first.next_action(self.view())
        first.observe(SimpleNamespace(tool="fs.list"),
                      SimpleNamespace(ok=True, error=None, data={"n": 1}))

        # New process: a fresh brain on the same store/scope.
        second = LLMBrain(ScriptedProvider(), "coder",
                          context_store=self.store, context_scope=self.scope)
        self.assertTrue(second._history, "history was not restored")
        self.assertIn("fs.list", json.dumps(second._history, ensure_ascii=False))
        # It must not open a *second* run: the restored opening state stays the
        # only one, and the next step continues from the observed result.
        await second.next_action(self.view())
        prompt = json.dumps(second._history, ensure_ascii=False)
        self.assertEqual(prompt.count("当前状态（JSON）"), 1)
        self.assertIn("工具结果", prompt)

    async def test_budget_triggers_a_summarised_compaction(self) -> None:
        small = AgentContextStore(self.path, max_tokens=600, compact_at=0.5,
                                  keep_tail=2)
        self.addCleanup(small.close)
        for index in range(10):
            small.append(self.scope, {"role": "assistant",
                                      "content": f"step {index} " + "y" * 120})
        provider = ScriptedProvider(summary="已读 10 个文件，还剩测试未跑。")
        brain = LLMBrain(provider, "coder", context_store=small,
                         context_scope=self.scope)
        await brain.next_action(self.view())

        stats = small.stats(self.scope)
        self.assertEqual(stats.summaries, 1)
        loaded = small.load(self.scope)
        self.assertTrue(loaded[0]["content"].startswith("早前进度摘要："))
        self.assertIn("还剩测试未跑", loaded[0]["content"])
        # The brain now works from the compacted history.
        self.assertIn("还剩测试未跑", json.dumps(brain._history, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
