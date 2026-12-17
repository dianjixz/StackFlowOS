"""Native tool-call arguments must be flat, not wrapped in ``{"args": ...}``.

E2E evidence: the lead model called ``task_update`` with
``{"args": {"task_id": "t-4", "patch": {...}}}`` and ``fs_list`` with
``{"args": {"path": "artifacts"}}``; the worker lost ``task_id`` (six
``argument 'task_id' is required`` failures -> TOOL_LOOP stopped) and silently
listed the workspace root instead of ``artifacts``.  ``wait`` fell back to the
5s default instead of the requested 60s for the same reason.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from stackflowos.agents.brain import AgentView
from stackflowos.agents.models import Agent
from stackflowos.agents.tools import (TOOLS, ToolExecutor, _wait_seconds,
                                      tools_for)
from stackflowos.ai.llm import LLMBrain
from stackflowos.ai.prompts import tool_call_protocol
from stackflowos.ai.types import LLMResult, ToolCall, normalize_native_arguments
from stackflowos.config import SecurityCfg
from stackflowos.errors import BadRequest
from stackflowos.session.operator import OPERATOR_TOOLS
from tests.test_agent_tools import FakeSysAPI

TMP_ROOT = Path(__file__).resolve().parent.parent / ".stackflowos" / "tmp"


def _wrap(value: dict) -> dict:
    return {"args": dict(value)}


class NormalizeNativeArgumentsTests(unittest.TestCase):
    def test_unwraps_args_and_arguments_envelopes(self) -> None:
        self.assertEqual(
            normalize_native_arguments(
                {"args": {"task_id": "t-4", "patch": {"status": "todo"}}},
                TOOLS["task.update"].args),
            {"task_id": "t-4", "patch": {"status": "todo"}})
        self.assertEqual(
            normalize_native_arguments(
                {"arguments": {"path": "artifacts"}}, TOOLS["fs.list"].args),
            {"path": "artifacts"})
        self.assertEqual(
            normalize_native_arguments(
                {"args": {"seconds": 60}}, TOOLS["wait"].args),
            {"seconds": 60})

    def test_unwraps_repeated_wrappers(self) -> None:
        self.assertEqual(
            normalize_native_arguments(
                {"args": {"arguments": {"path": "artifacts"}}},
                TOOLS["fs.list"].args),
            {"path": "artifacts"})
        self.assertEqual(
            normalize_native_arguments(
                {"arguments": {"args": {"seconds": 30}}},
                TOOLS["wait"].args),
            {"seconds": 30})

    def test_flat_arguments_are_returned_unchanged(self) -> None:
        flat = {"path": "artifacts"}
        self.assertEqual(
            normalize_native_arguments(flat, TOOLS["fs.list"].args), flat)
        self.assertIsNot(normalize_native_arguments(flat, TOOLS["fs.list"].args),
                         flat)
        self.assertEqual(normalize_native_arguments(None, TOOLS["fs.list"].args),
                         {})

    def test_capability_call_keeps_its_own_args_parameter(self) -> None:
        expected = TOOLS["capability.call"].args
        flat = {"name": "mcp.weather", "args": {"city": "Hangzhou"}}
        self.assertEqual(normalize_native_arguments(flat, expected), flat)
        # A bare wrapper around the real {name, args} payload is unwrapped.
        self.assertEqual(
            normalize_native_arguments(_wrap(flat), expected), flat)
        self.assertEqual(
            normalize_native_arguments({"arguments": flat}, expected), flat)
        self.assertEqual(
            normalize_native_arguments({"args": {"args": flat}}, expected),
            flat)
        self.assertEqual(
            normalize_native_arguments({"args": {"arguments": flat}}, expected),
            flat)
        # A tool's own args object is not blindly promoted when it does not
        # look like {name, args}; the missing required name is still reported.
        self.assertEqual(
            normalize_native_arguments({"args": {"city": "Hangzhou"}}, expected),
            {"args": {"city": "Hangzhou"}})
        own_with_extra = {"args": {"foo": 1, "args": {"k": 2}}}
        self.assertEqual(
            normalize_native_arguments(own_with_extra, expected),
            own_with_extra)

    def test_every_tool_unwraps_single_and_double_envelopes(self) -> None:
        catalogue = list(TOOLS.items()) + list(OPERATOR_TOOLS.items())
        for name, spec in catalogue:
            flat = {key: ("x" if key != "args" else {"k": 1})
                    for key in spec.args}
            with self.subTest(tool=name):
                self.assertEqual(normalize_native_arguments(_wrap(flat),
                                                            spec.args), flat)
                self.assertEqual(
                    normalize_native_arguments({"arguments": flat}, spec.args),
                    flat)
                self.assertEqual(
                    normalize_native_arguments({"args": {"args": flat}},
                                               spec.args),
                    flat)


class _NativeProvider:
    """Provider double that always answers with native tool calls."""

    name = "scripted-native"
    model = "scripted-native"

    def __init__(self, calls: list[ToolCall]) -> None:
        self._calls = list(calls)
        self.requests: list[tuple[list[dict], list[dict] | None]] = []

    async def chat_with_tools(self, messages, tools=None, *, role=None,
                              project_id=None, on_delta=None, **kwargs):
        self.requests.append(([dict(item) for item in messages], tools))
        return LLMResult(text="", tool_calls=[self._calls.pop(0)])

    async def ping(self) -> dict:
        return {"ok": True}


class _LegacyProvider:
    """Provider double without native tool calling."""

    name = "scripted-legacy"
    model = "scripted-legacy"

    def __init__(self) -> None:
        self.calls: list[list[dict]] = []

    async def chat(self, messages, *, tools=None):
        self.calls.append([dict(item) for item in messages])
        return '{"finish": {"summary": "ok", "status": "done"}}'

    async def ping(self) -> dict:
        return {"ok": True}


def _lead_view() -> AgentView:
    return AgentView(
        agent=SimpleNamespace(id="agent-lead-1", role="lead", task_id=None),
        project={"id": "p-1", "name": "Demo", "goal": "目标",
                 "status": "active"},
        task=None,
        tasks=[],
        step=0,
        workspace="/tmp/ws",
    )


class LLMBrainNativeArgumentsTests(unittest.IsolatedAsyncioTestCase):
    async def test_wrapped_native_arguments_are_flattened(self) -> None:
        cases = (
            ("task_update",
             {"args": {"task_id": "t-4", "patch": {"status": "todo"}}},
             "task.update", {"task_id": "t-4", "patch": {"status": "todo"}}),
            ("task_note",
             {"args": {"task_id": "t-4", "text": "进度说明"}},
             "task.note", {"task_id": "t-4", "text": "进度说明"}),
            ("fs_list",
             {"args": {"path": "artifacts"}},
             "fs.list", {"path": "artifacts"}),
            ("wait",
             {"args": {"seconds": 60}},
             "wait", {"seconds": 60}),
            ("agent_spawn",
             {"args": {"role": "coder", "project_id": "p-1"}},
             "agent.spawn", {"role": "coder", "project_id": "p-1"}),
            ("capability_call",
             {"name": "mcp.weather", "args": {"city": "Hangzhou"}},
             "capability.call",
             {"name": "mcp.weather", "args": {"city": "Hangzhou"}}),
            ("capability_call",
             {"args": {"name": "mcp.weather", "args": {"city": "Hangzhou"}}},
             "capability.call",
             {"name": "mcp.weather", "args": {"city": "Hangzhou"}}),
            ("capability_call",
             {"arguments": {"name": "mcp.weather",
                            "args": {"city": "Hangzhou"}}},
             "capability.call",
             {"name": "mcp.weather", "args": {"city": "Hangzhou"}}),
            ("capability_call",
             {"args": {"args": {"name": "mcp.weather",
                                "args": {"city": "Hangzhou"}}}},
             "capability.call",
             {"name": "mcp.weather", "args": {"city": "Hangzhou"}}),
        )
        allowed = {spec.name for spec in tools_for("lead")}
        for wire_name, raw_args, internal, expected in cases:
            with self.subTest(tool=wire_name, raw_args=raw_args):
                provider = _NativeProvider(
                    [ToolCall(id="c1", name=wire_name,
                              arguments=dict(raw_args))])
                brain = LLMBrain(provider, "lead")
                action = await brain.next_action(_lead_view())
                self.assertEqual(action.tool, internal)
                self.assertEqual(action.args, expected)
                self.assertIn(internal, allowed)
                # Conversation history echoes the normalized flat arguments.
                recorded = brain._history[-1]["tool_calls"][0]
                self.assertEqual(
                    json.loads(recorded["function"]["arguments"]), expected)

    async def test_wrapped_wait_keeps_the_requested_seconds(self) -> None:
        provider = _NativeProvider([
            ToolCall(id="c1", name="wait",
                     arguments={"args": {"seconds": 60}}),
        ])
        action = await LLMBrain(provider, "lead").next_action(_lead_view())
        self.assertEqual(action.args, {"seconds": 60})
        # Without unwrapping this fell back to the 5.0s default.
        self.assertEqual(_wait_seconds(action.args), 60.0)

    async def test_missing_required_argument_survives_unwrapping(self) -> None:
        provider = _NativeProvider([
            ToolCall(id="c1", name="task_update",
                     arguments={"args": {"patch": {"status": "todo"}}}),
        ])
        action = await LLMBrain(provider, "lead").next_action(_lead_view())
        # Only the wrapper is stripped; the truly missing task_id is not
        # invented, so the executor still reports the required-argument error.
        self.assertEqual(action.tool, "task.update")
        self.assertEqual(action.args, {"patch": {"status": "todo"}})

    async def test_native_prompt_forbids_nested_args_envelope(self) -> None:
        provider = _NativeProvider([
            ToolCall(id="c1", name="wait",
                     arguments={"args": {"seconds": 60}}),
        ])
        await LLMBrain(provider, "lead").next_action(_lead_view())
        system = provider.requests[0][0][0]["content"]
        self.assertIn("原生工具调用协议", system)
        self.assertIn("扁平字段", system)
        self.assertIn("不要包在", system)
        self.assertIn("仅当无法使用原生工具调用", system)
        self.assertNotIn("输出协议：你的回复必须是一个 JSON 对象", system)
        self.assertNotIn('{"tool": "fs.write"', system)
        # The available tool catalogue still reaches the native model.
        self.assertIn("task.update", system)

    async def test_legacy_prompt_keeps_the_json_action_protocol(self) -> None:
        provider = _LegacyProvider()
        await LLMBrain(provider, "coder").next_action(_lead_view())
        system = provider.calls[0][0]["content"]
        self.assertIn("输出协议：你的回复必须是一个 JSON 对象", system)
        self.assertIn('{"tool": "fs.write"', system)
        self.assertNotIn("原生工具调用协议", system)

    def test_protocol_helper_defaults_to_legacy_and_opts_into_native(self) -> None:
        legacy = tool_call_protocol("lead")
        native = tool_call_protocol("lead", native=True)
        self.assertIn("输出协议：你的回复必须是一个 JSON 对象", legacy)
        self.assertNotIn("原生工具调用协议", legacy)
        self.assertIn("原生工具调用协议", native)
        self.assertIn("扁平字段", native)
        self.assertNotIn("你的回复必须是一个 JSON 对象", native)
        self.assertIn("task.update", native)


class ToolExecutorWrappedArgumentsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=TMP_ROOT))
        self.ws = self.tmp / "workspace"
        self.ws.mkdir()
        (self.ws / "artifacts").mkdir()
        (self.ws / "artifacts" / "note.txt").write_text(
            "artifact-marker\n", encoding="utf-8")
        self.coder_sys = FakeSysAPI()
        self.lead_sys = FakeSysAPI()
        self.coder = Agent(id="agent-coder-2", role="coder",
                           project_id="p-1", task_id="t-1")
        self.lead = Agent(id="agent-lead-1", role="lead",
                          project_id="p-1", task_id=None)
        self.executor = ToolExecutor(
            self.coder_sys, agent=self.coder, workspace=self.ws,
            security_config=SecurityCfg())
        self.lead_executor = ToolExecutor(
            self.lead_sys, agent=self.lead, workspace=self.ws,
            security_config=SecurityCfg())

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_fs_list_wrapped_path_lists_artifacts(self) -> None:
        args = normalize_native_arguments(
            {"args": {"path": "artifacts"}}, TOOLS["fs.list"].args)
        result = await self.executor.run("fs.list", args)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["path"], str(self.ws / "artifacts"))
        names = {entry["name"] for entry in result.data["entries"]}
        self.assertEqual(names, {"note.txt"})

    async def test_wait_wrapped_seconds_reaches_the_handler(self) -> None:
        args = normalize_native_arguments(
            {"args": {"seconds": 60}}, TOOLS["wait"].args)
        with mock.patch("stackflowos.agents.tools.asyncio.sleep",
                        new=mock.AsyncMock()) as sleeper:
            result = await self.executor.run("wait", args)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["waited_s"], 60.0)
        sleeper.assert_awaited_once_with(60.0)

    async def test_task_update_wrapped_arguments_reach_rpc(self) -> None:
        patch = {"status": "todo", "assignee": None}
        args = normalize_native_arguments(
            {"args": {"task_id": "t-4", "patch": patch}},
            TOOLS["task.update"].args)
        result = await self.lead_executor.run("task.update", args)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(self.lead_sys.actions("task.update"),
                         [{"task_id": "t-4", "patch": patch}])

    async def test_task_note_and_agent_spawn_wrapped_arguments_reach_rpc(self) -> None:
        note_args = normalize_native_arguments(
            {"args": {"task_id": "t-4", "text": "完成"}},
            TOOLS["task.note"].args)
        note = await self.lead_executor.run("task.note", note_args)
        self.assertTrue(note.ok, note.error)
        self.assertEqual(self.lead_sys.actions("task.note")[0]["task_id"], "t-4")
        self.assertEqual(self.lead_sys.actions("task.note")[0]["text"], "完成")

        spawn_args = normalize_native_arguments(
            {"args": {"role": "coder", "project_id": "p-1"}},
            TOOLS["agent.spawn"].args)
        spawn = await self.lead_executor.run("agent.spawn", spawn_args)
        self.assertTrue(spawn.ok, spawn.error)
        call = self.lead_sys.actions("agent.spawn")[0]
        self.assertEqual(call["role"], "coder")
        self.assertEqual(call["project_id"], "p-1")

    async def test_capability_call_wrapped_arguments_are_not_mis_split(self) -> None:
        self.coder_sys.responses["capability.call"] = {
            "content": "sunny", "provider": "mcp"}
        args = normalize_native_arguments(
            {"args": {"name": "mcp.weather", "args": {"city": "Hangzhou"}}},
            TOOLS["capability.call"].args)
        self.assertEqual(
            args, {"name": "mcp.weather", "args": {"city": "Hangzhou"}})
        result = await self.executor.run("capability.call", args)
        self.assertTrue(result.ok, result.error)
        call = self.coder_sys.actions("capability.call")[0]
        self.assertEqual(call["name"], "mcp.weather")
        self.assertEqual(call["args"], {"city": "Hangzhou"})

    async def test_missing_required_task_id_still_errors_with_hint(self) -> None:
        args = normalize_native_arguments({"args": {}}, TOOLS["task.update"].args)
        result = await self.lead_executor.run("task.update", args)
        self.assertFalse(result.ok)
        error = result.error or ""
        self.assertIn("task_id", error)
        self.assertIn('{"task_id": "t-4"}', error)
        self.assertEqual(self.lead_sys.actions("task.update"), [])
        self.assertEqual(self.lead_sys.actions("approval.request"), [])

    async def test_missing_required_shell_command_still_errors(self) -> None:
        args = normalize_native_arguments({"args": {}}, TOOLS["shell.exec"].args)
        result = await self.executor.run("shell.exec", args)
        self.assertFalse(result.ok)
        self.assertIn("command", result.error or "")
        self.assertEqual(self.coder_sys.actions("approval.request"), [])

    async def test_capability_call_builtin_misuse_names_the_direct_tool(self) -> None:
        self.coder_sys.errors["capability.call"] = BadRequest(
            "'task.update' is a built-in tool; the worker executor handles it")
        result = await self.executor.run(
            "capability.call", {"name": "task.update"})
        self.assertFalse(result.ok)
        error = result.error or ""
        self.assertIn("内置工具", error)
        self.assertIn("直接调用", error)
        self.assertIn("task.update", error)

    def test_capability_call_description_warns_against_builtin_tools(self) -> None:
        description = TOOLS["capability.call"].description
        self.assertIn("不要用它调用内置工具", description)
        for token in ("fs.*", "task.*", "shell.exec", "wait"):
            self.assertIn(token, description)
        self.assertIn("直接调用同名工具", description)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
