"""Extension: the pi agent surface (Phase 1 -- control plane).

Registered through the optional-extension contract in
``stackflowos/extensions.py``; the hub is untouched otherwise.  Posture A:
the pi process is an *operator-owned terminal* inside a project workspace.
Every tool execution is written to the audit stream, but SFO does not gate pi's
tools through ``approval.0``.  Both the spawn and the command routes therefore
require the ``operator`` role, fail-closed.

Routes
------
``POST /api/pi/command``      forward one pi RPC command, return its response
``POST /api/pi/stop``         shut one project's pi process down
``POST /api/pi/ui/respond``   answer a pi ``extension_ui_request`` dialog
``GET  /api/pi/state``        ``get_state`` (session id, model, cwd, ...)
``GET  /api/pi/thread``       ``get_messages`` (authoritative thread)
``GET  /api/pi/models``       ``get_available_models``
``GET  /api/pi/status``       runtime table: enabled, cli, processes

Events (all carry ``project_id``; ``*.delta`` is ephemeral by EventLog rule)::

    pi.run.start   pi.delta   pi.thinking.delta   pi.toolcall.start/end
    pi.tool.start  pi.tool.delta  pi.tool.end     pi.ui.request
    pi.run.end     pi.settled  pi.compaction.start/end  pi.event
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..errors import BadRequest, Conflict, Denied, NotFound
from ..projects.onboarding import workspace_path
from ..util.logging import get_logger
from ..web.api import current_auth
from .bridge import translate
from .runtime import PiRuntime

ROUTES = (
    ("POST", r"/api/pi/command"),
    ("POST", r"/api/pi/stop"),
    ("POST", r"/api/pi/ui/respond"),
    ("GET", r"/api/pi/state"),
    ("GET", r"/api/pi/thread"),
    ("GET", r"/api/pi/models"),
    ("GET", r"/api/pi/status"),
)


def _ok(data: Any, status: int = 200) -> tuple[int, dict]:
    return status, {"ok": True, "data": data}


def _require_auth(*, operator: bool = False) -> None:
    """Mirror ``agents.git_api.require_auth`` without cross-package coupling.

    ``current_auth()`` is ``None`` for in-process/test calls, which keeps the
    handlers unit-testable; a real request always carries a decision.
    """
    decision = current_auth()
    if decision is None:
        return
    if operator:
        role = getattr(decision, "role", None)
        if role is None or str(role) != "operator":
            raise Denied("operator role required")


class PiExtension:
    """pi agent control plane: processes, commands, audit projection."""

    name = "pi_agent"

    def __init__(self, app: Any) -> None:
        self.app = app
        self.log = get_logger("pi.api")
        self.runtime = PiRuntime(app, self._on_record, logger=self.log)

    # -- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        self.runtime.start_reaper()

    async def stop(self) -> None:
        await self.runtime.stop_all()

    async def on_config(self, config: Any) -> None:
        if not self.runtime.enabled:
            await self.runtime.stop_all()

    async def on_project_closed(self, project_id: str,
                                reason: str = "") -> None:
        """Stop this project's pi RPC process when the project closes.

        The hub calls this before archiving, deleting or completing a project
        so the child does not keep running in a workspace that is being
        removed (deleted projects purge their workspace right after).
        """
        result = await self.runtime.stop(str(project_id))
        if isinstance(result, dict) and result.get("stopped"):
            self.log.info("stopped pi process for %s (%s)",
                          project_id, reason or "project_closed")

    # -- event projection -------------------------------------------------
    def _on_record(self, project_id: str, record: dict) -> None:
        eventlog = getattr(self.app, "eventlog", None)
        if eventlog is None:
            return
        for event_type, data in translate(record):
            payload = dict(data)
            payload.setdefault("project_id", project_id)
            eventlog.append(event_type, payload,
                            source=f"pi.{project_id}",
                            project_id=project_id)

    # -- units / health ---------------------------------------------------
    def units(self) -> list[dict]:
        if not self.runtime.enabled:
            return []
        status = self.runtime.status()
        command = status.get("command") or []
        state = "ready" if status.get("available") else "degraded"
        if self.runtime.process_count():
            state = "ready"
        config = getattr(self.app, "config", None)
        host = getattr(getattr(config, "system", None), "host_label", "")
        return [{
            "work_id": "pi.0",
            "unit_id": "pi.0",
            "kind": "pi",
            "role": "host",
            "tier": "service",
            "label": "pi Agent",
            "project_id": None,
            "pid": None,
            "host": host,
            "transport": "inproc",
            "rpc_address": None,
            "events_address": None,
            "status": {"ready": "online", "degraded": "degraded"}.get(
                state, state),
            "state": state,
            "reason": "" if status.get("available") else (
                f"{command[0] if command else 'pi'} not found in PATH"),
            "abilities": [
                {"name": "pi.prompt", "scope": "system"},
                {"name": "pi.abort", "scope": "system"},
                {"name": "pi.session", "scope": "system"},
            ],
            "hwinfo": {},
            "meta": {"processes": len(status.get("processes") or []),
                     "command": command},
        }]

    def health(self) -> dict:
        status = self.runtime.status()
        return {
            "enabled": status.get("enabled"),
            "available": status.get("available"),
            "processes": len(status.get("processes") or []),
            "max_processes": status.get("max_processes"),
        }

    # -- routes -----------------------------------------------------------
    def routes(self) -> list[tuple[str, str, Any]]:
        return [
            ("POST", r"/api/pi/command", self.command),
            ("POST", r"/api/pi/stop", self.stop_project),
            ("POST", r"/api/pi/ui/respond", self.ui_respond),
            ("GET", r"/api/pi/state", self.state),
            ("GET", r"/api/pi/thread", self.thread),
            ("GET", r"/api/pi/models", self.models),
            ("GET", r"/api/pi/status", self.status),
        ]

    # -- helpers ----------------------------------------------------------
    def _workspace(self, project_id: str) -> Path:
        projects = getattr(self.app, "projects", None)
        if projects is None:
            raise NotFound("project store is unavailable")
        project = projects.get(str(project_id))
        workspace = workspace_path(project)
        if workspace is None:
            raise Conflict(f"project {project_id!r} has no workspace")
        if not Path(workspace).is_dir():
            raise NotFound(f"project workspace not found: {workspace}")
        return Path(workspace)

    @staticmethod
    def _body(body: Any) -> dict:
        if not isinstance(body, dict):
            raise BadRequest("request body must be a JSON object")
        return body

    @staticmethod
    def _project_id(payload: dict) -> str:
        project_id = str(payload.get("project_id") or "").strip()
        if not project_id:
            raise BadRequest("project_id is required")
        return project_id

    async def _forward(self, project_id: str, command: dict) -> dict:
        workspace = self._workspace(project_id)
        response = await self.runtime.command(project_id, workspace, command)
        return {
            "project_id": project_id,
            "command": response.get("command") or command.get("type"),
            "data": response.get("data"),
        }

    # -- handlers ---------------------------------------------------------
    async def command(self, match: Any, query: dict,
                      body: Any) -> tuple[int, dict]:
        """Forward one pi RPC command (``prompt``, ``abort``, ...)."""
        _require_auth(operator=True)
        payload = self._body(body)
        project_id = self._project_id(payload)
        raw = payload.get("command")
        if isinstance(raw, dict):
            command = dict(raw)
        else:
            command = {key: value for key, value in payload.items()
                       if key != "project_id"}
        kind = str(command.get("type") or "").strip()
        if not kind:
            raise BadRequest("command.type is required")
        if kind in ("extension_ui_response", "response"):
            raise BadRequest(
                "use POST /api/pi/ui/respond for extension UI answers")
        # Correlation ids belong to the runtime, not to the caller.
        command.pop("id", None)
        return _ok(await self._forward(project_id, command))

    async def state(self, match: Any, query: dict,
                    body: Any) -> tuple[int, dict]:
        _require_auth()
        project_id = self._project_id(query if isinstance(query, dict) else {})
        return _ok(await self._forward(project_id, {"type": "get_state"}))

    async def thread(self, match: Any, query: dict,
                     body: Any) -> tuple[int, dict]:
        _require_auth()
        project_id = self._project_id(query if isinstance(query, dict) else {})
        return _ok(await self._forward(project_id, {"type": "get_messages"}))

    async def models(self, match: Any, query: dict,
                     body: Any) -> tuple[int, dict]:
        _require_auth()
        project_id = self._project_id(query if isinstance(query, dict) else {})
        return _ok(await self._forward(
            project_id, {"type": "get_available_models"}))

    async def ui_respond(self, match: Any, query: dict,
                         body: Any) -> tuple[int, dict]:
        """Answer one ``extension_ui_request`` (confirm/select/input/editor)."""
        _require_auth(operator=True)
        payload = self._body(body)
        project_id = self._project_id(payload)
        request_id = payload.get("request_id") or payload.get("id")
        if not request_id:
            raise BadRequest("request_id is required")
        record: dict = {"type": "extension_ui_response",
                        "id": str(request_id)}
        for key in ("value", "confirmed", "cancelled", "text"):
            if key in payload:
                record[key] = payload[key]
        if len(record) == 2:
            raise BadRequest(
                "one of value/confirmed/cancelled/text is required")
        workspace = self._workspace(project_id)
        await self.runtime.send_raw(project_id, workspace, record)
        return _ok({"project_id": project_id, "request_id": str(request_id),
                    "sent": True})

    async def stop_project(self, match: Any, query: dict,
                           body: Any) -> tuple[int, dict]:
        _require_auth(operator=True)
        payload = self._body(body)
        project_id = self._project_id(payload)
        return _ok(await self.runtime.stop(project_id))

    async def status(self, match: Any, query: dict,
                     body: Any) -> tuple[int, dict]:
        _require_auth()
        data = self.runtime.status()
        data["generated_at"] = int(time.time() * 1000)
        return _ok(data)


def build(app: Any) -> PiExtension:
    """Extension entry point (called by ``extensions.load_extensions``)."""
    return PiExtension(app)


__all__ = ["PiExtension", "ROUTES", "build"]
