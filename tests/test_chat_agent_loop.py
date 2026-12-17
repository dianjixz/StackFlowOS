"""The chat assistant is an agent: it loops decide -> tool -> observe.

Before this, one turn could call exactly one tool and then had to answer from
the injected snapshot, so "先查 t-18 为什么阻塞，再把它解阻塞" was impossible and
every real question got one blind attempt.  These tests pin the loop contract:
several steps per turn, tool results fed back, unknown tools corrected, a stuck
model stopped, and an honest message when the step budget runs out.
"""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
import unittest
from pathlib import Path

from stackflowos.ai.types import LLMResult, ToolCall
from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.session.operator import (OPERATOR_TOOLS, native_tool_schemas,
                                          tool_names)

REPO = default_root()

#: Provider names must be wire-safe: OpenAI/Anthropic/Gemini all reject dots.
WIRE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class NativeProvider:
    """Scripted native-tool provider: pops one LLMResult per call."""

    name = "scripted-native"
    model = "scripted-native"

    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def chat_with_tools(self, messages, tools=None, *, tool_choice=None,
                              role=None, project_id=None, on_delta=None,
                              stream=None):
        self.calls.append({"messages": [dict(item) for item in messages],
                           "tools": tools})
        if not self.responses:
            return LLMResult(text="（脚本已用完）")
        item = self.responses.pop(0)
        return LLMResult(text=item) if isinstance(item, str) else item

    async def ping(self):
        return {"ok": True, "provider": self.name, "model": self.model}


class LegacyProvider:
    """Scripted JSON-protocol provider (no native tool calling)."""

    name = "scripted-legacy"
    model = "scripted-legacy"

    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    async def chat(self, messages, *, tools=None):
        self.calls.append([dict(item) for item in messages])
        return self.replies.pop(0) if self.replies else "（脚本已用完）"

    async def ping(self):
        return {"ok": True, "provider": self.name, "model": self.model}


def call(call_id: str, name: str, **args) -> LLMResult:
    return LLMResult(text="", tool_calls=[ToolCall(call_id, name, args)])


class ChatAgentLoopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    # -- helpers ----------------------------------------------------------
    def events(self, event_type: str) -> list[dict]:
        return [record.to_dict() for record in self.app.eventlog.tail(800)
                if record.type == event_type]

    @staticmethod
    def tool_messages(messages: list[dict]) -> list[dict]:
        return [item for item in messages if item.get("role") == "tool"]

    # -- the loop ---------------------------------------------------------
    async def test_several_tools_run_before_one_answer(self):
        provider = NativeProvider([
            call("c1", "unit_list"),
            call("c2", "sys_status"),
            "系统正常：15 个单元在线，0 个待审批。",
        ])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("把单元和系统状态都过一遍")

        self.assertIn("系统正常", answer)
        self.assertEqual(len(provider.calls), 3)
        # Step 2 must see step 1's output, or the loop is just retry spam.
        second = provider.calls[1]["messages"]
        self.assertEqual(self.tool_messages(second)[0]["tool_call_id"], "c1")
        self.assertIn("unit", self.tool_messages(second)[0]["content"])
        third = provider.calls[2]["messages"]
        self.assertEqual(len(self.tool_messages(third)), 2)

        steps = self.events("chat.step")
        self.assertEqual([row["data"]["tool"] for row in steps],
                         ["unit.list", "sys.status"])
        self.assertTrue(all(row["data"]["ok"] for row in steps))
        # Every tool call is still audited by the operator layer.
        audited = [row["data"].get("tool") for row in self.events("operator.action")]
        self.assertIn("unit.list", audited)
        self.assertIn("sys.status", audited)

    async def test_assistant_tool_calls_echo_wire_safe_names(self):
        provider = NativeProvider([call("c1", "unit.list"), "查完了。"])
        self.app.chat.provider = provider
        await self.app.chat._llm_reply("看看单元")

        echoed = [item for item in provider.calls[1]["messages"]
                  if item.get("role") == "assistant" and item.get("tool_calls")]
        self.assertTrue(echoed, "the loop must echo its own tool_calls")
        name = echoed[0]["tool_calls"][0]["function"]["name"]
        self.assertEqual(name, "unit_list")
        self.assertRegex(name, WIRE_NAME_RE)

    async def test_unknown_tool_is_fed_back_and_corrected(self):
        provider = NativeProvider([
            call("c1", "project.explode", project_id="p-3"),
            call("c2", "sys_status"),
            "换了个工具，查到了。",
        ])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("把 p-3 炸了重建")

        self.assertIn("查到了", answer)
        self.assertEqual(len(provider.calls), 3)
        feedback = self.tool_messages(provider.calls[1]["messages"])[0]["content"]
        self.assertIn("UNKNOWN_TOOL", feedback)
        self.assertIn("project.delete", feedback)   # the catalogue comes back
        ok_flags = [row["data"]["ok"] for row in self.events("chat.step")]
        self.assertEqual(ok_flags, [False, True])

    async def test_a_stuck_model_is_stopped_on_repeat(self):
        stuck = call("c1", "sys_status")
        provider = NativeProvider([stuck, call("c2", "sys_status"), "不应该到这"])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("反复查状态")

        self.assertIn("重复同一个调用", answer)
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(len(self.events("chat.step")), 1)

    async def test_the_repeat_limit_is_a_live_config_value(self):
        # The console writes operator.repeat_call_limit; the loop must
        # read it per turn (no restart) and allow that many identical calls.
        self.assertEqual(self.app.chat._loop_repeat_limit(), 1)
        await self.app.update_config({"operator": {"repeat_call_limit": 3}})
        self.assertEqual(self.app.chat._loop_repeat_limit(), 3)

        same = call("c1", "sys_status")
        provider = NativeProvider([same, call("c2", "sys_status"),
                                   call("c3", "sys_status"),
                                   call("c4", "sys_status"),
                                   "第四次重复应该被拦下"])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("反复查状态")

        self.assertIn("重复同一个调用", answer)
        self.assertIn("连续第 4 次", answer)
        self.assertEqual(len(provider.calls), 4)
        self.assertEqual(len(self.events("chat.step")), 3)

    async def test_repeat_detection_can_be_switched_off(self):
        await self.app.update_config({"operator": {"repeat_call_limit": 0}})
        self.assertEqual(self.app.chat._loop_repeat_limit(), 0)

        self.app.config.operator.max_tool_steps = 5
        same = call("c1", "sys_status")
        provider = NativeProvider([same, call("c2", "sys_status"),
                                   call("c3", "sys_status"),
                                   call("c4", "sys_status"),
                                   call("c5", "sys_status"),
                                   call("c6", "sys_status")])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("反复查状态")

        # 0 means off: only the step cap stops it, never the repeat guard.
        self.assertNotIn("重复同一个调用", answer)
        self.assertIn("已达到工具步数上限（5 步）", answer)
        self.assertEqual(len(provider.calls), 5)

    async def test_step_budget_runs_out_honestly(self):
        self.app.config.operator.max_tool_steps = 2
        provider = NativeProvider([
            call("c1", "unit_list"),
            call("c2", "sys_status", verbose=True),
            call("c3", "project_list"),
            call("c4", "approval_list"),
        ])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("一直查下去")

        self.assertIn("已达到工具步数上限（2 步）", answer)
        self.assertIn('"truncated": true', answer)
        self.assertIn('"remaining"', answer)
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(len(self.events("chat.step")), 2)
        # The operator must learn where the knob lives, not just that it bit.
        self.assertIn("operator.max_tool_steps", answer)

    async def test_the_step_budget_is_a_live_config_value(self):
        # The console writes ``operator.max_tool_steps`` via PATCH /api/config;
        # the loop must pick it up without a restart.
        self.assertEqual(self.app.chat._loop_max_steps(), 12)
        await self.app.update_config({"operator": {"max_tool_steps": 9}})
        self.assertEqual(self.app.chat._loop_max_steps(), 9)

        # Distinct args: the repeat guard must not be what stops this loop.
        provider = NativeProvider([call(f"c{i}", "unit_list", kind=f"k{i}")
                                   for i in range(12)])
        self.app.chat.provider = provider
        await self.app.chat._llm_reply("一直查下去")
        self.assertEqual(len(provider.calls), 9)
        self.assertEqual(len(self.events("chat.step")), 9)

    async def test_an_invalid_step_budget_is_refused(self):
        from stackflowos.errors import SfoError
        for bad in (65, -3):
            with self.subTest(value=bad):
                with self.assertRaises(SfoError):
                    await self.app.update_config(
                        {"operator": {"max_tool_steps": bad}})
        self.assertEqual(self.app.chat._loop_max_steps(), 12)

    async def test_an_invalid_repeat_limit_is_refused(self):
        from stackflowos.errors import SfoError
        for bad in (11, -1):
            with self.subTest(value=bad):
                with self.assertRaises(SfoError):
                    await self.app.update_config(
                        {"operator": {"repeat_call_limit": bad}})
        self.assertEqual(self.app.chat._loop_repeat_limit(), 1)

    async def test_zero_steps_means_no_cap(self):
        # 0 is the documented "unlimited" value: it must survive config
        # validation, reach the loop as 0, and let a long run finish instead of
        # being clamped to 1 step.
        await self.app.update_config({"operator": {"max_tool_steps": 0}})
        self.assertEqual(self.app.chat._loop_max_steps(), 0)

        provider = NativeProvider(
            [call(f"c{i}", "unit_list", kind=f"k{i}") for i in range(20)]
            + ["查完了。"])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("一直查下去")

        self.assertIn("查完了", answer)
        self.assertNotIn("已达到工具步数上限", answer)
        self.assertEqual(len(self.events("chat.step")), 20)

    async def test_a_failing_tool_is_observed_not_fatal(self):
        provider = NativeProvider([
            call("c1", "project.get", project_id="p-does-not-exist"),
            "查不到这个项目。",
        ])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("读一下 p-does-not-exist")

        self.assertIn("查不到", answer)
        payload = self.tool_messages(provider.calls[1]["messages"])[0]["content"]
        self.assertIn('"ok": false', payload)
        self.assertIn("error", payload)

    async def test_legacy_provider_keeps_the_json_contract(self):
        provider = LegacyProvider([
            '{"tool":"unit.list","args":{}}',
            "查完了，15 个单元在线。",
        ])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("看看单元")

        self.assertIn("15 个单元", answer)
        self.assertEqual(len(provider.calls), 2)
        # No ``tool`` role for these providers: the old user-role echo stays.
        tail = provider.calls[1][-1]
        self.assertEqual(tail["role"], "user")
        self.assertTrue(tail["content"].startswith("工具结果："))

    async def test_legacy_provider_translates_wire_safe_tool_names(self):
        # The native schema advertises ``unit_list`` while the operator
        # catalogue uses ``unit.list``.  A model that answers in the legacy
        # JSON protocol with the wire-safe spelling must still execute.
        provider = LegacyProvider([
            '{"tool":"unit_list","args":{}}',
            "查完了。",
        ])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("看看单元")

        self.assertIn("查完了", answer)
        steps = self.events("chat.step")
        self.assertEqual([row["data"]["tool"] for row in steps], ["unit.list"])
        self.assertTrue(steps[0]["data"]["ok"])
        audited = [row["data"].get("tool")
                   for row in self.events("operator.action")]
        self.assertIn("unit.list", audited)

    async def test_legacy_provider_unknown_tool_is_reported_not_executed(self):
        provider = LegacyProvider([
            '{"tool":"project_explode","args":{}}',
            "没有这个工具，我先停下。",
        ])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("炸一下")

        self.assertIn("没有这个工具", answer)
        steps = self.events("chat.step")
        self.assertEqual(len(steps), 1)
        self.assertFalse(steps[0]["data"]["ok"])
        payload = provider.calls[1][-1]["content"]
        self.assertIn("UNKNOWN_TOOL", payload)

    async def test_native_wrapped_arguments_are_unwrapped_for_operator_tools(self):
        # E2E: lead/chat models wrapped native arguments in {"args": {...}}.
        self.app.config.pi.enabled = True
        provider = NativeProvider([
            call("c1", "unit_list", args={"kind": "service"}),
            "查完了。",
        ])
        self.app.chat.provider = provider
        answer = await self.app.chat._llm_reply("看看服务单元")

        self.assertIn("查完了", answer)
        steps = self.events("chat.step")
        self.assertEqual([row["data"]["tool"] for row in steps], ["unit.list"])
        self.assertTrue(steps[0]["data"]["ok"])
        tool_messages = self.tool_messages(provider.calls[1]["messages"])
        payload = json.loads(tool_messages[-1]["content"])
        self.assertEqual(payload["data"]["filters"], {"tier": "service"})
        echoed = [item for item in provider.calls[1]["messages"]
                  if item.get("role") == "assistant" and item.get("tool_calls")]
        self.assertEqual(
            json.loads(echoed[0]["tool_calls"][0]["function"]["arguments"]),
            {"kind": "service"})
        system = provider.calls[0]["messages"][0]["content"]
        self.assertIn("扁平字段", system)
        self.assertIn("不要包在", system)

    async def test_no_operator_tools_still_answers(self):
        provider = NativeProvider(["我在，但这次没有可用的操作工具。"])
        self.app.chat.provider = provider
        # Simulate a build without the operator layer.
        self.app.operator_tool = None
        answer = await self.app.chat._llm_reply("你好")
        self.assertIn("我在", answer)

    # -- persistence ------------------------------------------------------
    async def test_a_fully_streamed_reply_is_still_persisted(self):
        """Regression: an early return dropped the reply from the transcript.

        2026-12-02 operator report: after Ctrl+Shift+R one message was missing.
        ``_reply`` streamed the tool step's preamble, then the final answer's
        chunks were already a suffix of the stream — and the method returned
        before ``_append``, so the server never stored the assistant message.
        """
        answer = "已经修好了。"

        class StreamingProvider:
            name = "scripted-native"
            model = "scripted-native"

            def __init__(self):
                self.responses = [
                    LLMResult(text="", tool_calls=[ToolCall("c1", "unit_list")]),
                    LLMResult(text=answer),
                ]

            async def chat_with_tools(self, messages, tools=None, *,
                                      on_delta=None, **kwargs):
                item = self.responses.pop(0)
                if on_delta is not None and item.text:
                    await on_delta({"type": "text", "text": item.text})
                return item

            async def ping(self):
                return {"ok": True, "provider": self.name}

        self.app.chat.provider = StreamingProvider()
        await self.app.chat.send_user("修一下")

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            history = self.app.chat.history(10)
            if history and history[-1]["role"] == "assistant":
                break
            await asyncio.sleep(0.05)
        history = self.app.chat.history(10)
        self.assertEqual(history[-1]["role"], "assistant")
        self.assertEqual(history[-1]["text"], answer)
        # The step audit travels with the message, so a refresh keeps it.
        tools = (history[-1].get("meta") or {}).get("tools") or []
        self.assertEqual([item["tool"] for item in tools], ["unit.list"])
        self.assertEqual(tools[0]["state"], "done")

    async def test_persisted_step_args_are_truncated_like_chat_step_events(self):
        long_kind = "k" * 500
        provider = NativeProvider([
            call("c1", "unit_list", kind=long_kind),
            "查完了。",
        ])
        self.app.chat.provider = provider
        await self.app.chat.send_user("用超长参数查一下")

        deadline = time.monotonic() + 10
        history: list[dict] = []
        while time.monotonic() < deadline:
            history = self.app.chat.history(10)
            if (history and history[-1]["role"] == "assistant"
                    and history[-1]["text"] == "查完了。"):
                break
            await asyncio.sleep(0.03)
        self.assertEqual(history[-1]["text"], "查完了。")
        tools = (history[-1].get("meta") or {}).get("tools") or []
        self.assertEqual([item["tool"] for item in tools], ["unit.list"])
        shown = tools[0]["args"]["kind"]
        self.assertLessEqual(len(shown), 120)
        self.assertTrue(shown.endswith("…"))

        # The chat.step event keeps the same clipping contract.
        steps = self.events("chat.step")
        self.assertEqual(steps[-1]["data"]["args"]["kind"], shown)
        self.assertLessEqual(len(steps[-1]["data"]["args"]["kind"]), 120)
        # The unclipped 500-char argument blob is not persisted in chat.json.
        state_path = self.app.paths.state_dir / "state" / "chat.json"
        self.assertNotIn(long_kind, state_path.read_text("utf-8"))

    # -- unit.list filters ------------------------------------------------
    async def test_unit_list_accepts_a_tier_word_in_kind(self):
        # The model passed kind="service" (a tier); an empty list made it report
        # "在线单元 0 个" and doubt the whole unit table.
        self.app.config.pi.enabled = True
        result = await self.app.operator_tool("unit.list", {"kind": "service"})
        self.assertTrue(result["ok"], result)
        units = result["data"]["units"]
        self.assertTrue(units)
        self.assertTrue(all(unit["tier"] == "service" for unit in units))
        self.assertIn("pi.0", {unit["unit_id"] for unit in units})
        self.assertEqual(result["data"]["filters"], {"tier": "service"})

    def test_empty_unit_filter_says_so_instead_of_zero(self):
        text = self.app.chat._explain_tool_result("unit.list", {
            "units": [], "filters": {"kind": "nope"}})
        self.assertIn("没有匹配的单元", text)
        self.assertIn("kind=nope", text)

    # -- tool schema ------------------------------------------------------
    def test_native_schemas_match_the_catalogue_and_stay_wire_safe(self):
        schemas = native_tool_schemas()
        # One schema per real tool; aliases are names, not extra tools.
        self.assertEqual(len(schemas), len(OPERATOR_TOOLS))
        names = [item["function"]["name"] for item in schemas]
        self.assertEqual(len(names), len(set(names)), "tool names must be unique")
        for name in names:
            self.assertRegex(name, WIRE_NAME_RE)
        specs = {item["function"]["name"]: item["function"] for item in schemas}
        self.assertIn("unit_list", specs)
        # ``string?`` must not become required: the tool can derive those.
        self.assertNotIn("required", specs["unit_list"]["parameters"])
        self.assertIn("project_id", specs["project_get"]["parameters"]["required"])
        self.assertEqual(
            specs["project_get"]["parameters"]["properties"]["project_id"]["type"],
            "string")


if __name__ == "__main__":
    unittest.main()
