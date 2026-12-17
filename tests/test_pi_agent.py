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
from stackflowos.pi_agent.runtime import ACTIVE_SESSION_FILE, PiProcess, PiRuntime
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


args = sys.argv[1:]
session_id = "s-1"
session_dir = ""
for index, arg in enumerate(args):
    if arg == "--session-id" and index + 1 < len(args):
        session_id = args[index + 1]
    elif arg == "--session-dir" and index + 1 < len(args):
        session_dir = args[index + 1]

# A marker pointing at a session pi cannot open: exit before the handshake so
# the runtime must clear the marker and fall back to a fresh session.
if session_id.startswith("broken"):
    sys.exit(1)

session_counter = 1
if session_id.startswith("s-"):
    try:
        session_counter = int(session_id[2:])
    except ValueError:
        pass
messages = []
fail_next_state = False


def state_payload():
    session_file = ""
    if session_dir:
        session_file = os.path.join(
            session_dir, f"2026-01-01T00-00-00-000Z_{session_id}.jsonl")
    return {"sessionId": session_id, "cwd": "/tmp", "model": "mock",
            "messageCount": len(messages), "sessionFile": session_file}


for line in sys.stdin:
    if not line.strip():
        continue
    record = json.loads(line)
    kind = record.get("type")
    rid = record.get("id")
    if kind == "get_state":
        if fail_next_state:
            fail_next_state = False
            out({"id": rid, "type": "response", "command": "get_state",
                 "success": False, "error": "state unavailable"})
        else:
            out({"id": rid, "type": "response", "command": "get_state",
                 "success": True, "data": state_payload()})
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
        if record.get("simulateCancel"):
            out({"id": rid, "type": "response", "command": "new_session",
                 "success": True, "data": {"cancelled": True}})
        else:
            session_counter += 1
            session_id = f"s-{session_counter}"
            messages = []
            if record.get("failStateAfter"):
                fail_next_state = True
            out({"id": rid, "type": "response", "command": "new_session",
                 "success": True, "data": {"cancelled": False}})
    elif kind in ("switch_session", "fork", "clone"):
        cancelled = bool(record.get("simulateCancel"))
        if not cancelled:
            session_counter += 1
            session_id = f"s-{session_counter}"
            messages = []
        out({"id": rid, "type": "response", "command": kind,
             "success": True, "data": {"cancelled": cancelled}})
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

    async def _command(self, command: dict,
                       project_id: str | None = None) -> tuple[int, dict]:
        return await self.api.handle(
            "POST", "/api/pi/command", {},
            self._body({"project_id": project_id or self.project.id,
                        "command": command}))

    async def _new_session(self, project_id: str | None = None,
                           **extra: object) -> tuple[int, dict]:
        return await self._command({"type": "new_session", **extra}, project_id)

    def _session_dir(self, project_id: str | None = None) -> Path:
        return self.runtime._session_dir(project_id or self.project.id)

    def _marker_path(self, project_id: str | None = None) -> Path:
        return self._session_dir(project_id) / ACTIVE_SESSION_FILE

    def _write_marker(self, payload: dict,
                      project_id: str | None = None) -> Path:
        path = self._marker_path(project_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def _read_marker(self, project_id: str | None = None) -> dict:
        return json.loads(self._marker_path(project_id).read_text(encoding="utf-8"))

    async def _simulate_hub_restart(self) -> PiRuntime:
        """Swap in a brand-new PiRuntime so only on-disk state survives."""
        await self.runtime.stop_all()
        fresh = PiRuntime(self.app, self.extension._on_record,
                          logger=self.extension.log)
        self.extension.runtime = fresh
        self.runtime = fresh
        return fresh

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
        self.assertNotIn("--session-id", process.command)
        self.assertIn("--session", process.command)
        self.assertEqual(process.command[process.command.index("--session") + 1],
                         str(newer))
        self.assertEqual(process.status()["resumed_from"], str(newer))

    async def test_first_spawn_asks_for_no_session(self) -> None:
        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        self.assertIsNone(process.resumed_from)
        self.assertNotIn("--session", process.command)
        self.assertNotIn("--session-id", process.command)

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

    # -- active-session marker (cross-restart new_session continuity) -------
    async def test_new_session_marker_keeps_empty_session_across_restart(self) -> None:
        """A fresh ``new_session`` survives a hub restart, not the old thread.

        pi only writes the new session's ``.jsonl`` after the first prompt; the
        marker lets ``--session-id`` reopen that same empty session instead of
        ``_resume_target`` falling back to the previous non-empty conversation.
        """
        session_dir = self._session_dir()
        session_dir.mkdir(parents=True, exist_ok=True)
        old = session_dir / "2026-12-01T00-00-00-000Z_old-conv.jsonl"
        old_text = ('{"type": "session", "version": 3, "id": "old-conv"}\n'
                    '{"type": "message", "id": "m1"}\n')
        old.write_text(old_text, encoding="utf-8")
        os.utime(old, (1_000, 1_000))

        status, payload = await self._new_session()
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["command"], "new_session")
        self.assertEqual(payload["data"]["data"], {"cancelled": False})

        marker = self._marker_path()
        self.assertTrue(marker.is_file(), "new_session must persist the marker")
        data = self._read_marker()
        self.assertEqual(data["sessionId"], "s-2")
        self.assertTrue(str(data["sessionFile"]).endswith("_s-2.jsonl"))
        self.assertIsInstance(data["saved_at"], int)
        self.assertGreater(data["saved_at"], 0)
        self.assertEqual(old.read_text(encoding="utf-8"), old_text)

        # Simulate a hub restart: only the state dir (and marker) survives.
        await self._simulate_hub_restart()
        status, payload = await self.api.handle(
            "GET", "/api/pi/state", {"project_id": self.project.id}, b"")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["data"]["sessionId"], "s-2")
        self.assertEqual(payload["data"]["data"]["messageCount"], 0)

        process = self.runtime.get(self.project.id)
        self.assertIsNotNone(process)
        assert process is not None
        self.assertIn("--session-id", process.command)
        self.assertEqual(process.command[process.command.index("--session-id") + 1],
                         "s-2")
        # pi rejects --session-id combined with --session.
        self.assertNotIn("--session", process.command)
        self.assertEqual(process.resumed_from, Path(data["sessionFile"]))
        status, payload = await self.api.handle(
            "GET", "/api/pi/thread", {"project_id": self.project.id}, b"")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["data"]["messages"], [])
        # The previous conversation file is preserved, never deleted.
        self.assertTrue(old.is_file())
        self.assertEqual(old.read_text(encoding="utf-8"), old_text)

    async def test_new_session_cancelled_does_not_move_marker(self) -> None:
        status, payload = await self._new_session()
        self.assertEqual(status, 200, payload)
        before = self._marker_path().read_text(encoding="utf-8")
        self.assertEqual(self._read_marker()["sessionId"], "s-2")

        status, payload = await self._new_session(simulateCancel=True)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["data"], {"cancelled": True})
        # The extension vetoed the switch: the previous session is still active.
        self.assertEqual(self._marker_path().read_text(encoding="utf-8"), before)
        self.assertEqual(self._read_marker()["sessionId"], "s-2")

    async def test_session_switch_updates_marker(self) -> None:
        status, payload = await self._new_session()
        self.assertEqual(status, 200, payload)
        self.assertEqual(self._read_marker()["sessionId"], "s-2")

        status, payload = await self._command({
            "type": "switch_session",
            "sessionPath": str(self._session_dir() / "other.jsonl"),
        })
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["data"], {"cancelled": False})
        self.assertEqual(self._read_marker()["sessionId"], "s-3")

    async def test_state_failure_after_switch_keeps_previous_marker(self) -> None:
        status, payload = await self._new_session()
        self.assertEqual(status, 200, payload)
        self.assertEqual(self._read_marker()["sessionId"], "s-2")

        # pi accepts new_session, but the follow-up get_state fails: the command
        # still succeeds and the previous marker is kept, not corrupted.
        status, payload = await self._new_session(failStateAfter=True)
        self.assertEqual(status, 200, payload)
        self.assertEqual(self._read_marker()["sessionId"], "s-2")

    async def test_corrupt_or_invalid_marker_falls_back_to_latest_session(self) -> None:
        session_dir = self._session_dir()
        session_dir.mkdir(parents=True, exist_ok=True)
        older = session_dir / "2026-11-01T00-00-00-000Z_old.jsonl"
        older.write_text('{"type": "session"}\n', encoding="utf-8")
        newer = session_dir / "2026-11-02T00-00-00-000Z_new.jsonl"
        newer.write_text('{"type": "session"}\n', encoding="utf-8")
        os.utime(older, (1_000, 1_000))
        os.utime(newer, (2_000, 2_000))

        marker = self._marker_path()
        marker.write_text("{not json", encoding="utf-8")
        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        self.assertNotIn("--session-id", process.command)
        self.assertIn("--session", process.command)
        self.assertEqual(process.resumed_from, newer)
        self.assertFalse(marker.exists(), "a corrupt marker must be cleared")

        await self.runtime.stop(self.project.id)
        self._write_marker({"sessionId": "../evil", "sessionFile": "",
                            "saved_at": 1})
        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        self.assertNotIn("--session-id", process.command)
        self.assertIn("--session", process.command)
        self.assertEqual(process.resumed_from, newer)
        self.assertFalse(marker.exists(), "an invalid marker id must be cleared")

        await self.runtime.stop(self.project.id)
        marker.write_bytes(b"\xff\xfe\x00not utf-8")
        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        self.assertNotIn("--session-id", process.command)
        self.assertIn("--session", process.command)
        self.assertEqual(process.resumed_from, newer)
        self.assertFalse(marker.exists(), "an undecodable marker must be cleared")

        await self.runtime.stop(self.project.id)
        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        self.assertNotIn("--session-id", process.command)
        self.assertIn("--session", process.command)
        self.assertEqual(process.resumed_from, newer)
        self.assertFalse(marker.exists())

    async def test_broken_marker_session_falls_back_to_fresh(self) -> None:
        """A marker whose session cannot be opened is cleared, not fatal."""
        session_dir = self._session_dir()
        session_dir.mkdir(parents=True, exist_ok=True)
        old = session_dir / "2026-12-01T00-00-00-000Z_old.jsonl"
        old.write_text('{"type": "session"}\n', encoding="utf-8")
        self._write_marker({"sessionId": "broken-1",
                            "sessionFile": str(session_dir / "broken-1.jsonl"),
                            "saved_at": 1})

        process = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        self.assertTrue(process.alive)
        self.assertIsNone(process.resumed_from)
        # Fell back to a brand-new session, not to the old .jsonl nor the marker.
        self.assertNotIn("--session-id", process.command)
        self.assertNotIn("--session", process.command)
        self.assertFalse(self._marker_path().exists())
        self.assertTrue(old.is_file(), "old session files are never deleted")

    async def test_active_markers_are_isolated_per_project(self) -> None:
        other = self.app.projects.create("Other Pi Project", "second project")
        self._write_marker({"sessionId": "s-a", "sessionFile": "", "saved_at": 1})
        self._write_marker({"sessionId": "s-b", "sessionFile": "", "saved_at": 1},
                           other.id)

        first = await self.runtime.acquire(
            self.project.id, workspace_path(self.project))
        second = await self.runtime.acquire(other.id, workspace_path(other))
        self.assertEqual(first.command[first.command.index("--session-id") + 1],
                         "s-a")
        self.assertEqual(second.command[second.command.index("--session-id") + 1],
                         "s-b")
        self.assertNotIn("--session", first.command)
        self.assertNotIn("--session", second.command)

        status, payload = await self._new_session()
        self.assertEqual(status, 200, payload)
        self.assertEqual(self._read_marker()["sessionId"], "s-2")
        self.assertEqual(self._read_marker(other.id)["sessionId"], "s-b")

        status, payload = await self.api.handle(
            "GET", "/api/pi/state", {"project_id": other.id}, b"")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["data"]["sessionId"], "s-b")

    async def test_marker_write_failure_does_not_fail_new_session(self) -> None:
        session_dir = self._session_dir()
        with mock.patch("stackflowos.pi_agent.runtime.os.replace",
                        side_effect=OSError("disk full")):
            status, payload = await self._new_session()
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["command"], "new_session")
        self.assertFalse(self._marker_path().exists())
        leftovers = list(session_dir.glob(f".{ACTIVE_SESSION_FILE}.*.tmp"))
        self.assertEqual(leftovers, [], "a failed marker write must clean its tmp file")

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

    # -- project lifecycle stops the pi RPC process ----------------------
    async def _start_pi_process(self) -> None:
        status, payload = await self._prompt()
        self.assertEqual(status, 200, payload)
        self.assertTrue(await _wait_for(lambda: self._events("pi.settled")),
                        "pi prompt never settled")
        self.assertTrue(
            await _wait_for(lambda: self.project.id in self.runtime._procs),
            "pi process did not start")
        self.assertEqual(self.runtime.process_count(), 1)

    async def test_archive_project_stops_pi_process(self) -> None:
        await self._start_pi_process()
        result = await self.app.archive_project(self.project.id)
        self.assertEqual(result["project"]["status"], "archived")
        self.assertNotIn(self.project.id, self.runtime._procs)
        self.assertEqual(self.runtime.process_count(), 0)

    async def test_delete_project_stops_pi_process_before_purge(self) -> None:
        await self._start_pi_process()
        result = await self.app.delete_project(self.project.id,
                                              confirm=self.project.name)
        self.assertEqual(result["deleted"], self.project.id)
        self.assertNotIn(self.project.id, self.runtime._procs)
        self.assertEqual(self.runtime.process_count(), 0)

    async def test_complete_project_stops_pi_process(self) -> None:
        await self._start_pi_process()
        card = await self.app.complete_project(self.project.id)
        self.assertEqual(card["status"], "done")
        self.assertNotIn(self.project.id, self.runtime._procs)
        self.assertEqual(self.runtime.process_count(), 0)

    async def test_on_project_closed_calls_runtime_stop(self) -> None:
        calls: list[str] = []

        class FakeRuntime:
            enabled = False

            async def stop(self, project_id: str) -> dict:
                calls.append(project_id)
                return {"project_id": project_id, "stopped": True}

            async def stop_all(self) -> None:
                return None

        self.extension.runtime = FakeRuntime()
        await self.extension.on_project_closed("p-9", "project_deleted")
        self.assertEqual(calls, ["p-9"])


if __name__ == "__main__":
    unittest.main()
