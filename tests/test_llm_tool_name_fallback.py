"""Wire-safe tool names on the text JSON fallback path (task-1 regression).

OpenAI/Anthropic/Gemini reject dotted names, so native schemas advertise
``shell_exec`` / ``project_health`` / ``fs_read`` while the tool catalogue and
executor use ``shell.exec`` / ``project.health`` / ``fs.read``.  The native
``tool_calls`` parser already translated names back, but the text JSON path
compared the raw payload value against the dotted allow-list, so a model that
fell back to JSON after seeing the wire-safe schemas failed with
``未知工具 'shell_exec'``.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from stackflowos.agents.brain import AgentView
from stackflowos.agents.tools import TOOLS, get_tool, tools_for
from stackflowos.ai.llm import LLMBrain
from stackflowos.ai.providers import internal_tool_name, provider_tool_name
from stackflowos.ai.types import ToolCall
from stackflowos.errors import BadRequest


class _TextProvider:
    """Legacy provider double: replies come from a queued list."""

    name = "scripted"
    model = "scripted"

    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[list[dict], list[dict] | None]] = []

    async def chat(self, messages, *, tools=None):
        self.calls.append(([dict(item) for item in messages], tools))
        return self.replies.pop(0)

    async def ping(self):
        return {"ok": True}


class TextJsonToolNameTests(unittest.IsolatedAsyncioTestCase):
    def _view(self) -> AgentView:
        return AgentView(
            agent=SimpleNamespace(id="agent-coder-2", role="coder",
                                  task_id="t-1"),
            project={"id": "p-1", "name": "Demo", "goal": "目标",
                     "status": "active"},
            task={"id": "t-1", "title": "实现", "description": "写代码",
                  "status": "doing", "artifacts": []},
            step=1,
            workspace="/tmp/ws",
        )

    async def test_text_json_accepts_wire_safe_names(self) -> None:
        allowed = {spec.name for spec in tools_for("coder")}
        cases = (
            ("shell_exec", "shell.exec", {"command": "true"}),
            ("project_health", "project.health", {}),
            ("fs_read", "fs.read", {"path": "a.txt"}),
        )
        for wire, internal, args in cases:
            with self.subTest(wire=wire):
                action, error = LLMBrain._parse(
                    {"tool": wire, "args": args}, allowed)
                self.assertEqual(error, "")
                self.assertEqual(action.tool, internal)
                self.assertEqual(action.args, args)

    async def test_next_action_executes_a_wire_safe_text_reply(self) -> None:
        provider = _TextProvider([
            '{"tool": "shell_exec", "args": {"command": "true"}}',
            '{"finish": {"summary": "完成"}}',
        ])
        brain = LLMBrain(provider, "coder")
        action = await brain.next_action(self._view())
        self.assertEqual(action.tool, "shell.exec")
        self.assertEqual(action.args, {"command": "true"})
        # The prompt still advertises the dotted internal names.
        messages, tools = provider.calls[0]
        self.assertIn("shell.exec", messages[0]["content"])
        self.assertTrue(any(tool["name"] == "shell.exec" for tool in tools))

    async def test_native_parser_and_text_parser_share_the_hint(self) -> None:
        allowed = {"fs.read", "shell.exec", "wait"}
        action, error = LLMBrain._parse_tool_call(
            ToolCall(id="c1", name="fs_read", arguments={"path": "x"}),
            allowed)
        self.assertEqual(error, "")
        self.assertEqual(action.tool, "fs.read")

        for raw_name in ("fs_nope", "not_a_tool"):
            with self.subTest(raw_name=raw_name):
                action, error = LLMBrain._parse(
                    {"tool": raw_name, "args": {}}, allowed)
                self.assertIsNone(action)
                self.assertIn("未知工具", error)
                self.assertIn("可用", error)
                self.assertIn("带点号", error)

                action, error = LLMBrain._parse_tool_call(
                    ToolCall(id="c2", name=raw_name, arguments={}), allowed)
                self.assertIsNone(action)
                self.assertIn("未知工具", error)
                self.assertIn("可用", error)
                self.assertIn("带点号", error)

    async def test_truly_unknown_text_tool_retries_then_fails(self) -> None:
        provider = _TextProvider([
            '{"tool": "not_a_tool", "args": {}}',
            '{"tool": "not_a_tool", "args": {}}',
            '{"tool": "not_a_tool", "args": {}}',
        ])
        action = await LLMBrain(provider, "coder").next_action(self._view())
        self.assertEqual(action.finish["status"], "failed")
        summary = action.finish["summary"]
        self.assertIn("未知工具", summary)
        self.assertIn("可用", summary)
        self.assertIn("带点号", summary)


class ExecutionEntryToolNameTests(unittest.TestCase):
    def test_get_tool_accepts_wire_safe_and_internal_spellings(self) -> None:
        self.assertEqual(get_tool("shell_exec").name, "shell.exec")
        self.assertEqual(get_tool("project_health").name, "project.health")
        self.assertEqual(get_tool("fs_read").name, "fs.read")
        self.assertEqual(get_tool("shell.exec").name, "shell.exec")

    def test_get_tool_still_rejects_unknown_names_with_catalogue(self) -> None:
        with self.assertRaises(BadRequest) as caught:
            get_tool("shell_nope")
        detail = caught.exception.detail or {}
        self.assertIn("shell.exec", detail.get("tools", []))

    def test_every_real_tool_round_trips_through_the_wire_name(self) -> None:
        for name in TOOLS:
            with self.subTest(name=name):
                wire = provider_tool_name(name)
                self.assertEqual(internal_tool_name(wire, TOOLS), name)
                self.assertEqual(get_tool(wire).name, name)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
