"""pi agent control plane: runtime framing, command correlation, audit events.

The tests never launch a real pi: a small stand-in speaks the same JSONL
protocol, which is exactly what the runtime is allowed to assume.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from stackflowos.app import App
from stackflowos.config import Config, ConfigError, default_root
from stackflowos.errors import Unavailable
from stackflowos.pi_agent.runtime import PiProcess
from stackflowos.projects.onboarding import workspace_path
from stackflowos.web.api import WebAPI

REPO = default_root()

#: Minimal ``pi --mode rpc`` stand-in.  It answers the readiness handshake,
#: then for ``prompt`` it streams two text deltas (one containing U+2028),
#: a tool lifecycle and the run boundaries.  One record is written with CRLF
#: and one containing raw U+2028 to exercise LF-only framing.
FAKE_PI = r'''
import json
import os
import sys


def out(record, ending="\n"):
    sys.stdout.write(json.dumps(record, ensure_ascii=False) + ending)
    sys.stdout.flush()


session_id = "s-1"
messages = []


for line in sys.stdin:
    if not line.strip():
        continue
    record = json.loads(line)
    kind = record.get("type")
    rid = record.get("id")
    if kind == "get_state":
        out({"id": rid, "type": "response", "command": "get_state",
             "success": True,
             "data": {"sessionId": session_id, "cwd": "/tmp",
                      "model": "mock", "messageCount": len(messages)}})
    elif kind == "get_messages":
        out({"id": rid, "type": "response", "command": "get_messages",
             "success": True, "data": {"messages": messages}})
    elif kind == "get_available_models":
        out({"id": rid, "type": "response",
             "command": "get_available_models", "success": True,
             "data": {"models": [{"id": "mock", "name": "mock"}]}})
    elif kind == "prompt":
        out({"id": rid, "type": "response", "command": "prompt",
             "success": True, "data": {"disposition": "started"}})
        messages.append({"id": "u-1", "role": "user", "timestamp": 1,
                         "content": [{"type": "text",
                                      "text": record.get("message", "")}]})
        messages.append({"id": "a-1", "role": "assistant", "timestamp": 2,
                         "content": [{"type": "text",
                                      "text": "Hello\u2028world"}]})
        out({"type": "agent_start"})
        out({"type": "message_update",
             "assistantMessageEvent": {"type": "text_delta",
                                       "contentIndex": 0, "delta": "Hel"}})
        out({"type": "message_update",
             "assistantMessageEvent": {"type": "text_delta",
                                       "contentIndex": 0,
                                       "delta": "lo\u2028world"}})
        out({"type": "tool_execution_start", "toolCallId": "c1",
             "toolName": "bash", "args": {"command": "ls"}}, ending="\r\n")
        out({"type": "tool_execution_end", "toolCallId": "c1",
             "toolName": "bash", "isError": False, "durationMs": 3,
             "result": {"content": [{"type": "text", "text": "ok"}]}})
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled", "aborted": False})
    elif kind == "abort":
        out({"id": rid, "type": "response", "command": "abort",
             "success": True, "data": {"aborted": True}})
        out({"type": "agent_settled", "aborted": True})
    elif kind == "new_session":
        session_id = "s-2"
        messages = []
        out({"id": rid, "type": "response", "command": "new_session",
             "success": True, "data": {}})
    elif kind == "boom":
        out({"id": rid, "type": "response", "command": "boom",
             "success": False, "error": "model not found: nope/nope"})
    elif kind == "extension_ui_response":
        pass
    else:
        out({"id": rid, "type": "response", "command": kind,
             "success": False, "error": "unsupported"})
'''


async def _wait_for(condition, timeout: float = 5.0) -> bool:
    """Await a predicate without blocking the loop the pi reader runs on."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        await asyncio.sleep(0.02)
    return False


class PiAgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        base = REPO / ".stackflowos" / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="pi-agent-", dir=str(base))
        self.tmp = Path(self._tmp.name)
        self.fake = self.tmp / "fake_pi.py"
        self.fake.write_text(FAKE_PI, encoding="utf-8")

        cfg = Config.load(root=self.tmp, state_dir=self.tmp)
        cfg.pi.enabled = True
        cfg.pi.command = [sys.executable, str(self.fake)]
        cfg.pi.command_timeout_s = 10.0
        cfg.pi.startup_timeout_s = 10.0
        self.app = App(cfg)
        await self.app.start()
        self.project = self.app.projects.create("Pi Project", "exercise pi")
        self.extension = next(
            ext for ext in self.app.extensions
            if getattr(ext, "name", "") == "pi_agent")
        self.runtime = self.extension.runtime
        self.api = WebAPI(self.app)

    async def asyncTearDown(self) -> None:
        await self.runtime.stop_all()
        await self.app.stop()
        self._tmp.cleanup()

    # -- helpers ----------------------------------------------------------
    def _body(self, payload: dict) -> bytes:
        return json.dumps(payload).encode("utf-8")

    def _events(self, event_type: str, project_id: str | None = None) -> list[dict]:
        rows = [record.to_dict() for record in self.app.eventlog.tail(500)
                if record.type == event_type]
        if project_id is not None:
            rows = [row for row in rows if row["data"].get("project_id") == project_id]
        return rows

    async def _prompt(self) -> tuple[int, dict]:
        return await self.api.handle(
            "POST", "/api/pi/command", {},
            self._body({"project_id": self.project.id,
                        "command": {"type": "prompt", "message": "hi"}}))

    # -- tests ------------------------------------------------------------
    async def test_prompt_streams_deltas_and_audits_tools(self) -> None:
        status, payload = await self._prompt()
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["command"], "prompt")
        self.assertEqual(payload["data"]["data"]["disposition"], "started")

        self.assertTrue(await _wait_for(lambda: self._events("pi.settled")),
                        "no settle")

        deltas = self._events("pi.delta", self.project.id)
        self.assertEqual("".join(row["data"]["text"] for row in deltas),
                         "Hello\u2028world")

        starts = self._events("pi.tool.start", self.project.id)
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["data"]["tool_name"], "bash")
        self.assertEqual(starts[0]["data"]["args"], {"command": "ls"})

        ends = self._events("pi.tool.end", self.project.id)
        self.assertEqual(len(ends), 1)
        self.assertFalse(ends[0]["data"]["is_error"])
        self.assertEqual(ends[0]["data"]["output"], "ok")

        for event_type in ("pi.run.start", "pi.run.end", "pi.settled"):
            self.assertTrue(self._events(event_type, self.project.id),
                            f"missing {event_type}")
        self.assertTrue(self._events("pi.run.end")[0]["data"]["message_count"] == 0)

    async def test_stream_deltas_are_ephemeral(self) -> None:
        await self._prompt()
        self.assertTrue(await _wait_for(lambda: self._events("pi.settled")))
        durable = (self.tmp / "events").glob("*.jsonl")
        text = "\n".join(path.read_text(encoding="utf-8") for path in durable)
        self.assertNotIn('"pi.delta"', text)
        self.assertIn('"pi.tool.start"', text)

    async def test_thread_and_state_round_trip(self) -> None:
        status, payload = await self.api.handle(
            "GET", "/api/pi/state", {"project_id": self.project.id}, b"")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["data"]["sessionId"], "s-1")

        status, payload = await self.api.handle(
            "GET", "/api/pi/thread", {"project_id": self.project.id}, b"")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["data"]["messages"], [])

    async def test_new_session_resets_thread_and_session_state(self) -> None:
        """`new_session` is forwarded and the next state/thread are fresh."""
        status, payload = await self._prompt()
        self.assertEqual(status, 200, payload)
        self.assertTrue(await _wait_for(lambda: self._events("pi.settled")))

        status, payload = await self.api.handle(
            "GET", "/api/pi/state", {"project_id": self.project.id}, b"")
        self.assertEqual(payload["data"]["data"]["sessionId"], "s-1")
        self.assertEqual(payload["data"]["data"]["messageCount"], 2)

        status, payload = await self.api.handle(
            "POST", "/api/pi/command", {},
            self._body({"project_id": self.project.id,
                        "command": {"type": "new_session"}}))
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["command"], "new_session")

        status, payload = await self.api.handle(
            "GET", "/api/pi/state", {"project_id": self.project.id}, b"")
        self.assertEqual(payload["data"]["data"]["sessionId"], "s-2")
        self.assertEqual(payload["data"]["data"]["messageCount"], 0)
        status, payload = await self.api.handle(
            "GET", "/api/pi/thread", {"project_id": self.project.id}, b"")
        self.assertEqual(payload["data"]["data"]["messages"], [])

    async def test_new_session_works_before_the_first_prompt(self) -> None:
        """The header button also works on a project whose pi is not spawned."""
        status, payload = await self.api.handle(
            "POST", "/api/pi/command", {},
            self._body({"project_id": self.project.id,
                        "command": {"type": "new_session"}}))
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["command"], "new_session")
        status, payload = await self.api.handle(
            "GET", "/api/pi/state", {"project_id": self.project.id}, b"")
        self.assertEqual(payload["data"]["data"]["sessionId"], "s-2")

    async def test_failed_command_maps_to_400(self) -> None:
        status, payload = await self.api.handle(
            "POST", "/api/pi/command", {},
            self._body({"project_id": self.project.id,
                        "command": {"type": "boom"}}))
        self.assertEqual(status, 400, payload)
        self.assertIn("model not found", payload["error"]["message"])

    async def test_viewer_cannot_command(self) -> None:
        status, payload = await self.api.handle(
            "POST", "/api/pi/command", {},
            self._body({"project_id": self.project.id,
                        "command": {"type": "prompt", "message": "hi"}}),
            auth=SimpleNamespace(role="viewer", id="u-viewer"))
        self.assertEqual(status, 403, payload)

    async def test_disabled_config_refuses_with_409(self) -> None:
        self.app.config.pi.enabled = False
        status, payload = await self._prompt()
        self.assertEqual(status, 409, payload)
        self.assertIn("disabled", payload["error"]["message"])

    async def test_missing_executable_is_503(self) -> None:
        await self.runtime.stop(self.project.id)
        self.app.config.pi.command = ["/nonexistent/pi-binary"]
        status, payload = await self._prompt()
        self.assertEqual(status, 503, payload)

    async def test_idle_process_is_reaped(self) -> None:
        await self._prompt()
        self.assertTrue(await _wait_for(
            lambda: self.runtime.get(self.project.id) is not None))
        # Let the turn settle first: a child with a prompt in flight is exempt.
        self.assertTrue(await _wait_for(lambda: self._events("pi.settled")))
        reaped = await self.runtime.reap_idle(now=time.time() + 10_000)
        self.assertIn(self.project.id, reaped)
        self.assertIsNone(self.runtime.get(self.project.id))

    async def test_health_and_unit_descriptor(self) -> None:
        health = self.extension.health()
        self.assertTrue(health["enabled"])
        self.assertEqual(health["processes"], 0)
        units = self.extension.units()
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]["unit_id"], "pi.0")
        self.assertEqual(units[0]["tier"], "service")

    async def test_ui_response_is_forwarded(self) -> None:
        status, payload = await self.api.handle(
            "POST", "/api/pi/ui/respond", {},
            self._body({"project_id": self.project.id,
                        "request_id": "req-1", "confirmed": True}))
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["data"]["sent"])

    async def test_config_validation_rejects_bad_pi_section(self) -> None:
        with self.assertRaises(ConfigError):
            Config.load(root=self.tmp, state_dir=self.tmp).apply(
                {"pi": {"max_processes": 0}})

    # -- session continuity -----------------------------------------------
    async def test_respawn_reopens_the_latest_session(self) -> None:
        """A new child must reopen the newest session, not start an empty one.

        ``--session-dir`` only moves the storage: without ``--session`` a
        reaped/evicted child comes back with an empty thread, which is the
        "refresh and the history is gone" report.
        """
        session_dir = self.runtime._session_dir(self.project.id)
        session_dir.mkdir(parents=True, exist_ok=True)
        older = session_dir / "2026-11-01T00-00-00-000Z_old.jsonl"
        older.write_text('{"type": "session"}\n', encoding="utf-8")
        newer = session_dir / "2026-11-02T00-00-00-000Z_new.jsonl"
        newer.write_text('{"type": "session"}\n', encoding="utf-8")
        empty = session_dir / "2026-11-03T00-00-00-000Z_empty.jsonl"
        empty.write_text("", encoding="utf-8")
        os.utime(older, (1_000, 1_000))
        os.utime(newer, (2_000, 2_000))
        os.utime(empty, (3_000, 3_000))

        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        self.assertEqual(process.resumed_from, newer)
        self.assertIn("--session", process.command)
        self.assertEqual(process.command[process.command.index("--session") + 1],
                         str(newer))
        self.assertEqual(process.status()["resumed_from"], str(newer))

    async def test_first_spawn_asks_for_no_session(self) -> None:
        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        self.assertIsNone(process.resumed_from)
        self.assertNotIn("--session", process.command)

    async def test_a_bad_session_file_falls_back_to_a_fresh_one(self) -> None:
        session_dir = self.runtime._session_dir(self.project.id)
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / "broken.jsonl").write_text("not json\n",
                                                   encoding="utf-8")
        original = PiProcess.start
        seen: list[Path | None] = []

        async def flaky(process: PiProcess, *, timeout: float) -> None:
            seen.append(process.resumed_from)
            if process.resumed_from is not None:
                raise Unavailable("cannot open session")
            await original(process, timeout=timeout)

        with mock.patch.object(PiProcess, "start", flaky):
            process = await self.runtime.acquire(
                self.project.id, workspace_path(self.project))

        self.assertEqual(len(seen), 2)
        self.assertIsNone(seen[-1])
        self.assertIsNone(process.resumed_from)
        self.assertTrue(process.alive)

    async def test_running_turn_is_not_reaped(self) -> None:
        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        process.busy = True
        process.last_used = time.time() - 10_000.0
        self.assertEqual(await self.runtime.reap_idle(now=time.time()), [])
        self.assertIs(self.runtime.get(self.project.id), process)

        process.busy = False
        self.assertEqual(await self.runtime.reap_idle(now=time.time()),
                         [self.project.id])

    async def test_prompt_clears_busy_when_the_turn_settles(self) -> None:
        await self._prompt()
        self.assertTrue(await _wait_for(lambda: self._events("pi.settled")))
        process = self.runtime.get(self.project.id)
        self.assertIsNotNone(process)
        self.assertTrue(await _wait_for(lambda: not process.busy))


if __name__ == "__main__":
    unittest.main()
