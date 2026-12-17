"""The assistant's shell: operator authority, but bounded and audited.

docs/architecture.md §6.4 says the chat assistant *is* the operator's proxy, so
it must be able to run the operator's own commands (2026-12-02 report: "助手竟然
没有 shell 权限").  The safety story is not "no shell" but "shell that cannot
hurt the console": wall-clock timeout with a process-group kill, capped capture,
a secret-stripped environment, and the worker-grade OS sandbox when enabled.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import shlex
import tempfile
import time
import unittest
from pathlib import Path

from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.session.shell import clamp_timeout, run_shell, shell_env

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
            "shell.exec", {
                "command": "python3 -c \"print('hello-shell')\"",
            })
        self.assertTrue(result["ok"], result)
        data = result["data"]
        self.assertEqual(data["exit_code"], 0)
        self.assertIn("hello-shell", data["stdout"])
        self.assertFalse(data["timed_out"])
        self.assertTrue(data["log"].endswith(".log"))
        self.assertTrue(any(row["data"].get("tool") == "shell.exec"
                            for row in self.audit()),
                        "shell.exec must be audited like every operator tool")

    async def test_nonzero_exit_is_reported_not_hidden(self):
        result = await self.app.operator_tool(
            "shell.exec", {
                "command": (
                    "python3 -c \"import sys; print('boom', file=sys.stderr); "
                    "raise SystemExit(3)\""),
            })
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["exit_code"], 3)
        self.assertIn("boom", result["data"]["stderr"])

    async def test_timeout_kills_the_process_group(self):
        started = time.monotonic()
        result = await self.app.operator_tool(
            "shell.exec", {
                "command": "python3 -c \"import time; time.sleep(30)\"",
                "timeout_s": 1,
            })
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
        result = await self.app.operator_tool("shell.exec", {
            "command": (
                "python3 -c \"import os; "
                "print(os.environ.get('SFO_TEST_API_TOKEN', 'missing')); "
                "print(os.environ.get('SFO_TEST_PLAIN', 'missing'))\""),
        })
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
        result = await self.app.operator_tool(
            "shell.exec", {"command": "python3 -c \"print('hi')\""})
        self.assertFalse(result["ok"])
        self.assertIn("allow_shell", result["error"])

    async def test_bad_timeout_is_refused(self):
        for bad in (0, -1, "abc", True, float("inf")):
            with self.subTest(timeout=bad):
                result = await self.app.operator_tool(
                    "shell.exec", {
                        "command": "python3 -c \"print('hi')\"",
                        "timeout_s": bad,
                    })
                self.assertFalse(result["ok"], f"{bad!r} should be refused")

    async def test_workspace_escape_is_denied_and_logged(self):
        result = await self.app.operator_tool(
            "shell.exec", {"command": "ls", "cwd": str(self.tmp.parent)})
        self.assertFalse(result["ok"])
        self.assertIn("workspace", result["error"])
        log_rows = self._operator_log_rows()
        self.assertEqual(log_rows[-1]["approval"], "denied")
        self.assertIn("cwd outside", log_rows[-1]["error"])

    async def test_command_whitelist_and_dangerous_patterns_fail_closed(self):
        outside = await self.app.operator_tool(
            "shell.exec", {"command": "echo should-not-run"})
        self.assertFalse(outside["ok"])
        self.assertIn("not in operator.shell_commands", outside["error"])

        dangerous = await self.app.operator_tool(
            "shell.exec", {"command": "python3 -c \"import os; "
                                       "os.system('sudo true')\""})
        self.assertFalse(dangerous["ok"])
        self.assertIn("hard-denied", dangerous["error"])
        rows = self._operator_log_rows()
        self.assertTrue(all(row["approval"] == "denied" for row in rows[-2:]))

    def _operator_log_rows(self) -> list[dict]:
        directory = self.tmp / "logs" / "operator"
        files = sorted(directory.glob("*.log"))
        self.assertTrue(files, "operator shell must write logs/operator")
        return [json.loads(line) for line in
                files[-1].read_text(encoding="utf-8").splitlines() if line]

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
                                 {"command": "python3 -c "
                                             "\"print('from-the-assistant')\""})]),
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


class OperatorProjectReadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()
        self.project = self.app.projects.create("Read Project", "pagination")
        self.workspace = Path(self.project.workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    async def test_project_read_pages_by_real_utf8_bytes(self):
        payload = ("alpha\n" * 1200).encode("utf-8")
        (self.workspace / "large.txt").write_bytes(payload)
        first = await self.app.operator_tool("project.read", {
            "project_id": self.project.id,
            "path": "large.txt",
            "offset": 0,
            "limit": 4096,
        })
        self.assertTrue(first["ok"], first)
        data = first["data"]
        self.assertEqual(data["total_bytes"], len(payload))
        self.assertEqual(data["offset"], 0)
        self.assertEqual(data["next_offset"], 4096)
        self.assertTrue(data["truncated"])
        self.assertEqual(data["content"].encode("utf-8"), payload[:4096])

        second = await self.app.operator_tool("project.read", {
            "project_id": self.project.id,
            "path": "large.txt",
            "offset": data["next_offset"],
            "limit": 65536,
        })
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["data"]["next_offset"], None)
        self.assertFalse(second["data"]["truncated"])

    async def test_project_read_aligns_to_utf8_boundary_and_honours_alias(self):
        raw = "a好b".encode("utf-8")
        (self.workspace / "unicode.txt").write_bytes(raw)
        result = await self.app.operator_tool("project.read", {
            "project_id": self.project.id,
            "path": "unicode.txt",
            "offset": 2,
            "max_bytes": 10,
        })
        self.assertTrue(result["ok"], result)
        data = result["data"]
        self.assertEqual(data["offset"], 4)
        self.assertEqual(data["content"], "b")
        self.assertEqual(data["total_bytes"], len(raw))

    async def test_project_read_output_reaches_the_model_without_4k_clip(self):
        text = "0123456789\n" * 900
        (self.workspace / "ten-k.txt").write_text(text, encoding="utf-8")
        content, _summary = await self.app.chat._run_tool(
            self.app.operator_tool, "project.read", {
                "project_id": self.project.id,
                "path": "ten-k.txt",
            }, 1)
        result = json.loads(content)
        self.assertFalse(result["data"]["truncated"])
        self.assertEqual(result["data"]["total_bytes"],
                         len(text.encode("utf-8")))
        self.assertEqual(result["data"]["content"], text)


class OperatorRemoveTests(unittest.IsolatedAsyncioTestCase):
    """Removal is allowed, but only inside the operator workspace."""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)
        self.app = App(Config.load(root=self.tmp, state_dir=self.tmp / "state"))
        await self.app.start()

    async def asyncTearDown(self):
        await self.app.stop()
        self._tmp.cleanup()

    async def test_remove_inside_workspace_is_allowed(self):
        victim = self.tmp / "victim.txt"
        victim.write_text("bye", "utf-8")
        result = await self.app.operator_tool("shell.exec", {
            "command": "rm -f victim.txt", "cwd": str(self.tmp)})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["exit_code"], 0)
        self.assertFalse(victim.exists())

    async def test_remove_outside_workspace_is_denied(self):
        result = await self.app.operator_tool("shell.exec", {
            "command": "rm -f /etc/hostname", "cwd": str(self.tmp)})
        self.assertFalse(result["ok"])
        self.assertIn("workspace", result["error"])

    async def test_remove_of_workspace_root_is_denied(self):
        result = await self.app.operator_tool("shell.exec", {
            "command": "rm -rf .", "cwd": str(self.tmp)})
        self.assertFalse(result["ok"])
        self.assertIn("root", result["error"])

    async def test_remove_rf_on_root_stays_hard_denied(self):
        result = await self.app.operator_tool("shell.exec", {
            "command": "rm -rf /", "cwd": str(self.tmp)})
        self.assertFalse(result["ok"])
        self.assertIn("hard-denied", result["error"])


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class OperatorShellCancelTests(unittest.IsolatedAsyncioTestCase):
    """Cancelling a shell turn (the stop button) must kill its process group."""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            dir=str(REPO / ".stackflowos" / "tmp"))
        self.tmp = Path(self._tmp.name)

    async def asyncTearDown(self):
        self._tmp.cleanup()

    async def test_cancel_kills_shell_and_descendant(self):
        pids_file = self.tmp / "pids.txt"
        command = (f"sleep 30 & echo $$ $! > {shlex.quote(str(pids_file))}; "
                   "wait")
        task = asyncio.create_task(
            run_shell(command, cwd=self.tmp, timeout_s=60))
        pids: list[int] = []
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not pids:
                if pids_file.exists():
                    text = pids_file.read_text().strip()
                    if text:
                        pids = [int(part) for part in text.split()]
                        break
                await asyncio.sleep(0.02)
            self.assertEqual(len(pids), 2,
                             "shell and its sleep child must record their pids")

            started = time.monotonic()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            # Cancellation propagates promptly instead of waiting out the
            # command's remaining timeout (or a 2s exit grace).
            self.assertLess(time.monotonic() - started, 2.0)

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and any(
                    _pid_alive(pid) for pid in pids):
                await asyncio.sleep(0.05)
            for pid in pids:
                self.assertFalse(_pid_alive(pid),
                                 f"process {pid} survived cancellation")
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
            for pid in pids:
                if _pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass


if __name__ == "__main__":
    unittest.main()
