"""The assistant's shell: operator authority, but bounded and audited.

docs/architecture.md §6.4 says the chat assistant *is* the operator's proxy, so
it must be able to run the operator's own commands (2026-12-02 report: "助手竟然
没有 shell 权限").  The safety story is not "no shell" but "shell that cannot
hurt the console": wall-clock timeout with a process-group kill, capped capture,
a secret-stripped environment, and the worker-grade OS sandbox when enabled.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path

from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.session.shell import clamp_timeout, shell_env

REPO = default_root()


class OperatorShellTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    def audit(self) -> list[dict]:
        return [record.to_dict() for record in self.app.eventlog.tail(400)
                if record.type == "operator.action"]

    # -- the tool ---------------------------------------------------------
    async def test_the_assistant_can_run_a_command(self):
        result = await self.app.operator_tool(
            "shell.exec", {"command": "echo hello-shell"})
        self.assertTrue(result["ok"], result)
        data = result["data"]
        self.assertEqual(data["exit_code"], 0)
        self.assertIn("hello-shell", data["stdout"])
        self.assertFalse(data["timed_out"])
        self.assertTrue(any(row["data"].get("tool") == "shell.exec"
                            for row in self.audit()),
                        "shell.exec must be audited like every operator tool")

    async def test_nonzero_exit_is_reported_not_hidden(self):
        result = await self.app.operator_tool(
            "shell.exec", {"command": "sh -c 'echo boom >&2; exit 3'"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["exit_code"], 3)
        self.assertIn("boom", result["data"]["stderr"])

    async def test_timeout_kills_the_process_group(self):
        started = time.monotonic()
        result = await self.app.operator_tool(
            "shell.exec", {"command": "sleep 30", "timeout_s": 1})
        elapsed = time.monotonic() - started
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["data"]["timed_out"])
        self.assertLess(elapsed, 10.0, "the timeout did not bound the command")

    async def test_cwd_is_honoured_and_must_exist(self):
        target = self.tmp / "workdir"
        target.mkdir()
        (target / "marker.txt").write_text("x", "utf-8")
        result = await self.app.operator_tool(
            "shell.exec", {"command": "ls", "cwd": str(target)})
        self.assertTrue(result["ok"], result)
        self.assertIn("marker.txt", result["data"]["stdout"])
        self.assertEqual(result["data"]["cwd"], str(target))

        missing = await self.app.operator_tool(
            "shell.exec", {"command": "ls", "cwd": str(self.tmp / "nope")})
        self.assertFalse(missing["ok"])
        self.assertIn("not a directory", missing["error"])

    async def test_secret_environment_variables_are_not_inherited(self):
        os.environ["SFO_TEST_API_TOKEN"] = "super-secret-value"
        self.addCleanup(os.environ.pop, "SFO_TEST_API_TOKEN", None)
        os.environ["SFO_TEST_PLAIN"] = "visible"
        self.addCleanup(os.environ.pop, "SFO_TEST_PLAIN", None)
        result = await self.app.operator_tool("shell.exec", {"command": "env"})
        self.assertTrue(result["ok"], result)
        self.assertNotIn("super-secret-value", result["data"]["stdout"])
        self.assertIn("visible", result["data"]["stdout"])

    async def test_output_is_capped(self):
        result = await self.app.operator_tool(
            "shell.exec",
            {"command": "python3 -c \"print('x' * 300000)\""})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["data"]["truncated"])
        self.assertLessEqual(len(result["data"]["stdout"]), 200_000)

    async def test_allow_shell_false_switches_it_off(self):
        self.app.config.security.allow_shell = False
        result = await self.app.operator_tool("shell.exec", {"command": "echo hi"})
        self.assertFalse(result["ok"])
        self.assertIn("allow_shell", result["error"])

    async def test_bad_timeout_is_refused(self):
        for bad in (0, -1, "abc", True, float("inf")):
            with self.subTest(timeout=bad):
                result = await self.app.operator_tool(
                    "shell.exec", {"command": "echo hi", "timeout_s": bad})
                self.assertFalse(result["ok"], f"{bad!r} should be refused")

    # -- helpers ----------------------------------------------------------
    def test_shell_env_drops_secret_looking_names(self):
        env = shell_env({"PATH": "/bin", "DEEPSEEK_API_KEY": "k",
                         "SFO_RPC_TOKEN": "t", "PASSWORD": "p", "HOME": "/root"})
        self.assertEqual(env, {"PATH": "/bin", "HOME": "/root"})

    def test_clamp_timeout_bounds(self):
        self.assertEqual(clamp_timeout(None, maximum=30), 30)
        self.assertEqual(clamp_timeout(9999, maximum=600), 600)
        self.assertEqual(clamp_timeout("12", maximum=600), 12)

    # -- end to end through the chat loop ---------------------------------
    async def test_chat_loop_can_call_shell_and_answers_with_output(self):
        from stackflowos.ai.types import LLMResult, ToolCall

        class Provider:
            name = "scripted-native"
            model = "scripted-native"

            def __init__(self):
                self.responses = [
                    LLMResult(text="", tool_calls=[
                        ToolCall("c1", "shell_exec",
                                 {"command": "echo from-the-assistant"})]),
                    "命令输出：from-the-assistant",
                ]

            async def chat_with_tools(self, messages, tools=None, **kwargs):
                item = self.responses.pop(0)
                return LLMResult(text=item) if isinstance(item, str) else item

            async def ping(self):
                return {"ok": True, "provider": self.name}

        self.app.chat.provider = Provider()
        answer = await self.app.chat._llm_reply("用 shell 打印一句话")
        self.assertIn("from-the-assistant", answer)
        steps = [record.to_dict()["data"] for record in self.app.eventlog.tail(300)
                 if record.type == "chat.step"]
        self.assertEqual(steps[0]["tool"], "shell.exec")
        self.assertTrue(steps[0]["ok"])

    def test_shell_exec_is_in_the_prompt_catalogue(self):
        from stackflowos.session.operator import catalog_text
        self.assertIn("shell.exec", catalog_text())


if __name__ == "__main__":
    unittest.main()
