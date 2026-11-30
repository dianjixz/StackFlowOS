"""Regression tests for chat routing and honest tool summaries.

2026-11-26 operator report: "给StackFlowOS项目下达任务，改造它…" was answered
with the canned status card because the text also contained 状态摘要; the next
"？" died with ``ValueError: invalid literal for int()``.  These tests pin the
two behaviours: instructions reach the model, lookups stay cheap, and the
status card tells the truth about blocked/stalled projects.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from stackflowos.agents.roles import ROLES
from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.session.chat import _ROLE_IDS, _clip

REPO = default_root()

#: The exact shape of the message that was swallowed: a long brief-style quote
#: that happens to contain 状态, followed by an instruction.
LONG_INSTRUCTION = (
    "你前面说：每次醒来都得靠读状态摘要把自己拼起来，那个摘要很别扭。"
    "那你给StackFlowOS项目下达任务，改造它，达到你觉得舒服的情况"
)


class ScriptedProvider:
    name = "scripted"
    model = "scripted"

    def __init__(self, reply: str = "收到，我按你说的做。") -> None:
        self.reply = reply
        self.calls: list[list[dict]] = []

    async def chat(self, messages, *, tools=None):
        self.calls.append(messages)
        return self.reply

    async def ping(self):
        return {"ok": True, "provider": self.name, "model": self.model}


class ChatRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    def test_instruction_with_status_word_is_not_a_lookup(self):
        self.assertEqual(self.app.chat._detect_intent(LONG_INSTRUCTION), "chat")
        # Short, action-free messages still get the cheap deterministic answer.
        self.assertEqual(self.app.chat._detect_intent("现在的进度怎么样"), "status")
        self.assertEqual(self.app.chat._detect_intent("状态"), "status")
        self.assertEqual(self.app.chat._detect_intent("项目列表"), "projects")

    async def test_instruction_reaches_the_model(self):
        provider = ScriptedProvider()
        self.app.chat.provider = provider
        answer = await self.app.chat._compose(LONG_INSTRUCTION)
        self.assertEqual(answer, "收到，我按你说的做。")
        self.assertEqual(len(provider.calls), 1)
        # The live project/task context must still be in the prompt.
        self.assertIn("实时状态", provider.calls[0][0]["content"])

    async def test_status_text_surfaces_blocked_and_stalled_project(self):
        card = await self.app.create_project("停滞项目", "验证状态摘要",
                                             spawn_lead=False)
        task = self.app.projects.add_task(card["id"], "卡住的任务",
                                          "模型 400", role="reviewer")
        self.app.projects.task_update(task.id, {"status": "blocked"})
        text = self.app.chat._status_text()
        self.assertIn("阻塞 1", text)
        self.assertIn("停着", text)
        self.assertIn("卡住的任务", text)

    def test_unmapped_tool_result_is_not_a_fake_success(self):
        text = self.app.chat._explain_tool_result("custom.tool", {"a": 1})
        self.assertNotIn("操作完成", text)
        self.assertIn("custom.tool", text)

    def test_status_text_names_a_broken_service_unit(self):
        snap = {
            "projects": [], "agents": [], "approvals": [],
            "units": [
                {"unit_id": "sys.0", "kind": "sys", "tier": "system",
                 "state": "ready", "status": "online"},
                {"unit_id": "pi.0", "kind": "pi", "tier": "service",
                 "state": "degraded", "status": "degraded",
                 "reason": "pi not found in PATH"},
            ],
        }
        self.app.snapshot = lambda: snap
        text = self.app.chat._status_text()
        self.assertIn("pi.0", text)
        self.assertIn("异常单元", text)
        self.assertIn("not found", text)

    async def test_system_prompt_separates_units_from_project_agents(self):
        # pi.0 is a service unit with no project: the model needs the roster
        # rule or it answers "没有 pi agent" from the project agents list.
        provider = ScriptedProvider()
        self.app.chat.provider = provider
        await self.app.chat._llm_reply("pi agent 在不在")
        prompt = provider.calls[0][0]["content"]
        self.assertIn("pi.0", prompt)
        self.assertIn("units.list", prompt)
        self.assertIn("两套名册", prompt)

    def test_clip_cuts_at_a_sentence_boundary(self):
        text = "这是第一句比较长的结论。" + "后面还有很多很多内容" * 10
        self.assertEqual(_clip(text, 20), "这是第一句比较长的结论。…")
        self.assertEqual(_clip("短", 20), "短")


class ChatObjectRoutingTests(unittest.IsolatedAsyncioTestCase):
    """Object-level routing: "coder 工人 5 在做什么" is not the project card.

    2026-11-26 operator report: a sentence naming one worker (or one task) was
    answered with the project-wide status card.  These tests pin the routing
    contract (agent/task objects win over the project dashboard) and the shape
    of the detail renders, which the model-free path uses.
    """

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()
        self._real_agent_chat = self.app.agent_chat

    async def asyncTearDown(self):
        # The render tests swap in a lightweight agent_chat stub; restore the
        # real service so app.stop() shuts it down normally.
        self.app.agent_chat = self._real_agent_chat
        await self.app.stop()
        self._tmp.cleanup()

    # -- fixtures ---------------------------------------------------------
    def _fake_snapshot(self) -> dict:
        return {
            "projects": [{
                "id": "p-3", "name": "StackFlowOS", "status": "active",
                "progress": 41,
                "counts": {"done": 2, "doing": 1, "blocked": 3,
                           "todo": 0, "review": 0},
            }],
            "agents": [{
                "id": "agent-coder-5", "role": "coder",
                "display_name": "Coder · 工人 5", "status": "working",
                "model": "deepseek-flash", "task_id": "t-18",
                "project_id": "p-3", "error": "",
            }],
            "approvals": [{
                "id": "apr-1", "principal": "agent-coder-5",
                "capability": "shell.exec", "risk": "high",
            }],
            "units": [], "projects_payload": None,
        }

    def _stub_agent_detail(self, *, snapshot: dict | None = None) -> None:
        snap = snapshot if snapshot is not None else self._fake_snapshot()
        self.app.snapshot = lambda: snap
        self.app.agent_chat = SimpleNamespace(
            history=lambda agent_id, limit=8: [{
                "role": "assistant",
                "text": "正在做任务 t-18：读完了 health.py，准备加 brief 检查。",
            }],
        )

    # -- A: intent routing ------------------------------------------------
    def test_personal_questions_to_the_assistant_stay_chat(self):
        for text in (
            "你现在觉的怎么样",
            "你在这个系统里用的还舒服吗",
            "你在做什么",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.app.chat._detect_intent(text), "chat")

    def test_worker_references_route_to_agent_detail(self):
        for text in (
            "现在看到有一个coder 工人 5在工作，它在做什么",
            "agent-coder-5 在做什么",
            "工人 5 在做什么",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.app.chat._detect_intent(text), "agent_detail")

    def test_bare_task_id_routes_to_task_detail(self):
        self.assertEqual(self.app.chat._detect_intent("t-18 进度"), "task_detail")

    def test_stop_instruction_stays_chat(self):
        # An action, not a lookup: it must reach the model, never a detail card.
        self.assertEqual(self.app.chat._detect_intent("把 coder 5 停下来"), "chat")

    def test_system_lookups_keep_their_cards(self):
        self.assertEqual(self.app.chat._detect_intent("现在的进度怎么样"), "status")
        self.assertEqual(self.app.chat._detect_intent("状态"), "status")
        self.assertEqual(self.app.chat._detect_intent("项目列表"), "projects")

    # -- B: agent/task detail renders -------------------------------------
    def test_agent_detail_renders_identity_and_last_words(self):
        self._stub_agent_detail()
        text = self.app.chat._agent_detail_text("agent-coder-5")
        for needle in ("agent-coder-5", "Coder · 工人 5", "t-18",
                       "它最近说", "读完了 health.py"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_agent_detail_of_unknown_worker_says_not_found(self):
        self._stub_agent_detail()
        text = self.app.chat._agent_detail_text("agent-coder-9")
        self.assertIn("没找到", text)

    async def test_agent_detail_names_the_open_task_from_the_live_store(self):
        # t-18 is a dangling id in the fake roster, so pin the real-store path
        # with a task that actually exists: the detail must name its title.
        card = await self.app.create_project("路由渲染项目", "验证 Agent 详情",
                                             spawn_lead=False)
        task = self.app.projects.add_task(card["id"], "补上 brief 检查",
                                          "给 health.py 加 brief 检查",
                                          role="coder")
        snap = self._fake_snapshot()
        snap["agents"][0]["task_id"] = task.id
        self._stub_agent_detail(snapshot=snap)
        text = self.app.chat._agent_detail_text("agent-coder-5")
        self.assertIn(task.id, text)
        self.assertIn("补上 brief 检查", text)

    async def test_task_detail_renders_live_task(self):
        # Let the store assign the id/title/status (they are system-generated),
        # then ask the render to resolve that real id.
        card = await self.app.create_project("路由渲染项目", "验证任务详情",
                                             spawn_lead=False)
        task = self.app.projects.add_task(card["id"], "补上 brief 检查",
                                          "给 health.py 加 brief 检查",
                                          role="coder")
        text = self.app.chat._task_detail_text(task.id)
        self.assertIn(task.id, text)
        self.assertIn("补上 brief 检查", text)
        self.assertIn(card["name"], text)
        self.assertTrue("todo" in text or "待办" in text,
                        f"任务状态没有出现在详情里：{text!r}")

    # -- C: status card wording -------------------------------------------
    def test_status_card_reports_done_over_total(self):
        # counts: done 2 + doing 1 + blocked 3 = 6 total -> "完成 2/6".
        self.app.snapshot = lambda: self._fake_snapshot()
        text = self.app.chat._status_text()
        self.assertIn("完成 2/6", text)

    def test_status_card_explains_the_weighted_percentage(self):
        # 67% -> 41% after new tasks landed is the weighted mean, not a
        # regression; the card has to say so instead of looking broken.
        self.app.snapshot = lambda: self._fake_snapshot()
        self.assertIn("加权", self.app.chat._status_text())

    # -- D: role coverage and no-swallow guards ---------------------------
    def test_role_whitelist_covers_the_role_registry(self):
        # chat.py keeps a static list to avoid importing the agent runtime;
        # this pins it to roles.py so a new role cannot silently regress.
        self.assertEqual(set(_ROLE_IDS), set(ROLES))

    def test_architect_worker_is_answered_like_any_other(self):
        # architect is a first-class role ("Architect · 工人 2"); naming it
        # must not fall back to the project dashboard (original bug shape).
        snap = self._fake_snapshot()
        snap["agents"].append({
            "id": "agent-architect-2", "role": "architect",
            "display_name": "Architect · 工人 2", "status": "working",
            "model": "deepseek-flash", "task_id": None, "error": "",
        })
        self._stub_agent_detail(snapshot=snap)
        question = "agent-architect-2 在做什么"
        self.assertEqual(self.app.chat._detect_intent(question), "agent_detail")
        self.assertIn("agent-architect-2", self.app.chat._agent_detail_text(question))

    def test_imperatives_naming_workers_or_tasks_reach_the_model(self):
        # Naming a worker/task is not enough: an instruction still goes to the
        # model.  A bare blacklist leaked these ("工人 5 汇报一下").
        for text in (
            "工人 5 汇报一下",
            "让 t-18 继续",
            "把 t-18 的备注补一下",
            "评审 2 条意见",
            "帮我汇总 3 条结论",
            "工程师 2 人",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.app.chat._detect_intent(text), "chat")

    def test_opinion_about_creating_a_project_does_not_create_one(self):
        # "你觉得新建一个项目怎么样" used to match create_project and would
        # have created a real project from an opinion question.
        self.assertEqual(
            self.app.chat._detect_intent("你觉得新建一个项目怎么样"), "chat")

    def test_chat_context_surfaces_blocked_workers(self):
        # All workers stalled: the model still needs to see who is blocked and
        # why, otherwise "它怎么了" is answered from an empty roster.
        snap = self._fake_snapshot()
        snap["agents"].append({
            "id": "agent-coder-4", "role": "coder",
            "display_name": "Coder · 工人 4", "status": "blocked",
            "model": "deepseek-flash", "task_id": None,
            "error": "task.list 查询被策略拒绝",
        })
        self._stub_agent_detail(snapshot=snap)
        ctx = self.app.chat._chat_context(snap)
        stalled = {item["id"]: item for item in ctx["stalled_agents"]}
        self.assertIn("agent-coder-4", stalled)
        self.assertIn("策略拒绝", stalled["agent-coder-4"]["error"])

    def test_chat_context_names_units_instead_of_only_counting_them(self):
        # 2026-11-30 operator report: the assistant answered "本轮注入的状态里没有
        # pi agent" while ``pi.0`` was one of the 8 service units it had just
        # counted.  Counts alone cannot answer "pi 在不在".
        snap = self._fake_snapshot()
        snap["units"] = [
            {"unit_id": "sys.0", "kind": "sys", "tier": "system",
             "state": "ready", "status": "online", "project_id": None},
            {"unit_id": "llm.0", "kind": "llm", "tier": "service",
             "state": "ready", "status": "online", "project_id": None},
            {"unit_id": "pi.0", "kind": "pi", "tier": "service",
             "state": "ready", "status": "online", "project_id": None,
             "meta": {"processes": 1}},
        ]
        ctx = self.app.chat._chat_context(snap)
        rows = {row["unit_id"]: row for row in ctx["units"]["list"]}
        self.assertEqual(set(rows), {"sys.0", "llm.0", "pi.0"})
        self.assertEqual(rows["pi.0"]["kind"], "pi")
        self.assertEqual(rows["pi.0"]["project_id"], None)
        self.assertEqual(rows["pi.0"]["processes"], 1)
        self.assertEqual(ctx["units"]["by_tier"]["service"], 2)
        self.assertEqual(ctx["units"]["problems"], [])

    def test_chat_context_flags_a_broken_unit_with_its_reason(self):
        snap = self._fake_snapshot()
        snap["units"] = [
            {"unit_id": "sys.0", "kind": "sys", "tier": "system",
             "state": "ready", "status": "online"},
            {"unit_id": "pi.0", "kind": "pi", "tier": "service",
             "state": "degraded", "status": "degraded",
             "reason": "pi not found in PATH"},
        ]
        ctx = self.app.chat._chat_context(snap)
        problems = {row["unit_id"]: row for row in ctx["units"]["problems"]}
        self.assertIn("pi.0", problems)
        self.assertIn("not found", problems["pi.0"]["reason"])

    def test_unit_list_tool_result_names_each_unit(self):
        # The tool spec promises "列出在线单元"; rendering only a count made the
        # model say "我查了，15 个" and still fail to name pi.0.
        text = self.app.chat._explain_tool_result("unit.list", {"units": [
            {"unit_id": "sys.0", "kind": "sys", "state": "ready"},
            {"unit_id": "pi.0", "kind": "pi", "state": "degraded",
             "reason": "pi not found in PATH"},
        ]})
        self.assertIn("pi.0", text)
        self.assertIn("degraded", text)
        self.assertIn("not found", text)
        self.assertNotIn("操作完成", text)

    # -- E: measure words, "现在", side effects ---------------------------
    def test_measure_words_do_not_become_worker_numbers(self):
        # The clue gate alone would not catch these; the measure-word lookahead
        # is what keeps a quantity from parsing as a worker id.
        self.assertEqual(self.app.chat._detect_intent("主管 1 名在做什么"), "chat")
        self.assertEqual(self.app.chat._detect_intent("工程师 2 人的进度"), "status")

    def test_now_does_not_turn_an_imperative_into_a_lookup(self):
        self.assertEqual(self.app.chat._detect_intent("工人 5 现在汇报一下"), "chat")
        self.assertEqual(self.app.chat._detect_intent("让 t-18 现在继续"), "chat")

    def test_product_question_still_reaches_the_task_detail(self):
        # "产物在哪" is a lookup, not an imperative.
        self.assertEqual(self.app.chat._detect_intent("t-18 产物在哪"),
                         "task_detail")

    async def test_opinion_question_has_no_side_effect(self):
        # Intent alone is not enough: the opinion must not create a project.
        self.app.chat.provider = ScriptedProvider()
        before = len(self.app.projects.list())
        answer = await self.app.chat._compose("你觉得新建一个项目怎么样")
        self.assertEqual(answer, "收到，我按你说的做。")
        self.assertEqual(len(self.app.projects.list()), before)


if __name__ == "__main__":
    unittest.main()
