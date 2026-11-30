"""Long-lived ``pi --mode rpc`` subprocesses, one per project workspace.

This is the process layer of the pi integration.  It deliberately knows nothing
about HTTP or events; it owns exactly four things:

* spawning ``pi --mode rpc`` with the project workspace as ``cwd``,
* strict JSONL framing on stdin/stdout (split on LF only -- ``readline()``
  also breaks on U+2028/U+2029, which are legal inside JSON strings),
* correlating commands with their ``response`` record by ``id``,
* lifecycle: readiness handshake, command timeouts, graceful stdin-EOF
  shutdown, crash detection, idle reaping, and session resume (a respawn
  reopens the newest ``.jsonl`` in the project's session dir).

Posture A (operator-owned terminal): the pi process runs its own tools.  SFO
audits every tool execution (see :mod:`stackflowos.pi_agent.bridge`) but does
not gate it through ``approval.0``.  The screen that drives this runtime is
operator-only; that is the whole safety boundary.

Protocol reference: pi's ``docs/rpc.md`` and ``docs/json.md``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from ..errors import BadRequest, Conflict, NotFound, Timeout, Unavailable
from ..util.logging import get_logger

#: Refuse to buffer a single protocol record larger than this.  pi sends paths,
#: ids and message content; multi-megabyte single lines mean a protocol bug.
MAX_RECORD_BYTES = 16 * 1024 * 1024

#: How many stderr lines to keep for diagnostics (never parsed as protocol).
STDERR_KEEP = 40

RecordHandler = Callable[[str, dict], Any]

_LOG = get_logger("pi.runtime")


def _encode(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8") + b"\n"


class PiProcess:
    """One ``pi --mode rpc`` child process bound to a project workspace."""

    def __init__(self, project_id: str, command: list[str], cwd: Path,
                 env: dict[str, str], on_record: RecordHandler, *,
                 logger: Any | None = None,
                 resumed_from: Path | None = None) -> None:
        self.project_id = str(project_id)
        self.command = [str(item) for item in command]
        self.cwd = Path(cwd)
        self.env = env
        self.on_record = on_record
        self.log = logger or _LOG
        self.pid: int | None = None
        self.started_at = time.time()
        self.last_used = time.time()
        self.exit_code: int | None = None
        self.stderr: list[str] = []
        #: Session file this child reopened (``None`` = brand-new session).
        self.resumed_from = Path(resumed_from) if resumed_from else None
        #: A prompt is in flight (set on send, cleared on ``agent_settled``).
        self.busy = False
        self._proc: asyncio.subprocess.Process | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._tasks: list[asyncio.Task] = []
        self._closing = False

    # -- lifecycle --------------------------------------------------------
    @property
    def alive(self) -> bool:
        return (self._proc is not None and self._proc.returncode is None
                and not self._closing)

    async def start(self, *, timeout: float) -> None:
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in (self.env or {}).items()})
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.command,
                cwd=str(self.cwd),
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise Unavailable(
                f"pi executable not found: {self.command[0]!r}") from exc
        except OSError as exc:
            raise Unavailable(f"could not start pi: {exc}") from exc
        self.pid = self._proc.pid
        self._tasks.append(asyncio.create_task(
            self._pump_stdout(), name=f"pi-stdout-{self.project_id}"))
        self._tasks.append(asyncio.create_task(
            self._pump_stderr(), name=f"pi-stderr-{self.project_id}"))
        # Readiness check: a spawned process is not necessarily a speaking one.
        try:
            await self.send({"type": "get_state"}, timeout=timeout)
        except Exception:
            await self.close(grace=0.5)
            raise

    # -- protocol I/O -----------------------------------------------------
    async def send(self, command: dict, *, timeout: float) -> dict:
        """Write one command and return its ``response`` record."""
        if not self.alive:
            raise Unavailable(
                f"pi process for {self.project_id} is not running")
        rid = str(command.get("id") or f"pi-{uuid.uuid4().hex[:10]}")
        payload = dict(command)
        payload["id"] = rid
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self._pending[rid] = future
        self.last_used = time.time()
        if payload.get("type") == "prompt":
            self.busy = True
        try:
            await self._write(payload)
            response = await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(rid, None)
            self.busy = False
            raise Timeout(
                f"pi command {payload.get('type')!r} timed out after "
                f"{timeout:g}s") from exc
        except BaseException:
            self.busy = False
            raise
        finally:
            self._pending.pop(rid, None)
            self.last_used = time.time()
        if payload.get("type") == "prompt" and response.get("success") is False:
            self.busy = False
        return response

    async def send_raw(self, command: dict) -> None:
        """Write a record that produces no correlated response (UI answers)."""
        if not self.alive:
            raise Unavailable(
                f"pi process for {self.project_id} is not running")
        await self._write(dict(command))
        self.last_used = time.time()

    async def _write(self, payload: dict) -> None:
        stdin = self._proc.stdin if self._proc is not None else None
        if stdin is None:
            raise Unavailable("pi stdin is closed")
        try:
            stdin.write(_encode(payload))
            await stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise Unavailable("pi process closed its stdin") from exc

    async def _pump_stdout(self) -> None:
        stream = self._proc.stdout if self._proc is not None else None
        if stream is None:
            return
        buffer = bytearray()
        try:
            while True:
                chunk = await stream.read(65536)
                if not chunk:
                    break
                buffer.extend(chunk)
                if len(buffer) > MAX_RECORD_BYTES and b"\n" not in buffer:
                    self.log.error(
                        "pi %s protocol record exceeded %d bytes; restarting",
                        self.project_id, MAX_RECORD_BYTES)
                    break
                while True:
                    index = buffer.find(b"\n")
                    if index < 0:
                        break
                    raw = bytes(buffer[:index])
                    del buffer[:index + 1]
                    if raw.endswith(b"\r"):
                        raw = raw[:-1]
                    if not raw.strip():
                        continue
                    try:
                        record = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self.log.warning(
                            "pi %s emitted a non-JSON record (%d bytes)",
                            self.project_id, len(raw))
                        continue
                    if isinstance(record, dict):
                        await self._dispatch(record)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive
            self.log.exception("pi %s stdout pump failed", self.project_id)
        finally:
            self._fail_pending(
                Unavailable(f"pi process for {self.project_id} exited"))

    async def _pump_stderr(self) -> None:
        stream = self._proc.stderr if self._proc is not None else None
        if stream is None:
            return
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip()
                if not text:
                    continue
                self.stderr.append(text)
                if len(self.stderr) > STDERR_KEEP:
                    del self.stderr[0]
                self.log.debug("pi %s stderr: %s", self.project_id, text)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive
            self.log.debug("pi %s stderr pump failed", self.project_id,
                           exc_info=True)

    async def _dispatch(self, record: dict) -> None:
        # Any protocol traffic means the child is working: keep the idle reaper
        # from killing a long run that has no inbound commands of its own.
        self.last_used = time.time()
        if record.get("type") == "agent_settled":
            self.busy = False
        if record.get("type") == "response":
            rid = record.get("id")
            future = self._pending.get(str(rid)) if rid is not None else None
            if future is not None:
                if not future.done():
                    future.set_result(record)
                return
            if rid is None:
                # Parse-error response: no correlation id, still worth showing.
                await self._emit(record)
                return
        await self._emit(record)

    async def _emit(self, record: dict) -> None:
        try:
            result = self.on_record(self.project_id, record)
            if asyncio.iscoroutine(result):
                await result
        except Exception:  # pragma: no cover - a bad consumer must not kill pi
            self.log.exception("pi %s event sink failed", self.project_id)

    def _fail_pending(self, exc: Exception) -> None:
        pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(exc)

    # -- shutdown ---------------------------------------------------------
    async def close(self, *, grace: float = 5.0) -> None:
        self._closing = True
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            self.exit_code = await asyncio.wait_for(proc.wait(), timeout=grace)
        except asyncio.TimeoutError:
            proc.kill()
            try:
                self.exit_code = await asyncio.wait_for(proc.wait(), timeout=grace)
            except asyncio.TimeoutError:  # pragma: no cover - unkillable child
                self.exit_code = -1
        for task in self._tasks:
            task.cancel()
        self._tasks.clear()
        self._fail_pending(Unavailable(f"pi process for {self.project_id} closed"))

    def status(self) -> dict:
        return {
            "project_id": self.project_id,
            "pid": self.pid,
            "alive": self.alive,
            "started_at": int(self.started_at * 1000),
            "idle_s": round(max(0.0, time.time() - self.last_used), 1),
            "exit_code": self.exit_code,
            "busy": self.busy,
            "resumed_from": str(self.resumed_from) if self.resumed_from else None,
            "stderr_tail": self.stderr[-8:],
        }


class PiRuntime:
    """Owns the process table and the spawn/reap policy."""

    def __init__(self, app: Any, on_record: RecordHandler, *,
                 logger: Any | None = None) -> None:
        self.app = app
        self.on_record = on_record
        self.log = logger or _LOG
        self._procs: dict[str, PiProcess] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._reaper: asyncio.Task | None = None

    # -- config probes ----------------------------------------------------
    @property
    def cfg(self) -> Any:
        return getattr(getattr(self.app, "config", None), "pi", None)

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.cfg, "enabled", False))

    def command_argv(self) -> list[str]:
        raw = [str(item) for item in (getattr(self.cfg, "command", None) or [])]
        if not raw:
            raw = ["pi"]
        if raw[0].endswith((".js", ".mjs", ".cjs")):
            node = str(getattr(self.cfg, "node", "") or "node")
            raw = [node, *raw]
        return raw

    def available(self) -> bool:
        """Whether the configured executable exists (does not spawn it)."""
        command = self.command_argv()
        executable = command[0]
        if os.sep in executable or executable.startswith("."):
            return Path(executable).expanduser().exists()
        return shutil.which(executable) is not None

    def _session_dir(self, project_id: str) -> Path:
        paths = getattr(getattr(self.app, "config", None), "paths", None)
        base = Path(getattr(paths, "state_dir", Path(".stackflowos")))
        return base / "pi" / str(project_id)

    def _resume_target(self, project_id: str) -> Path | None:
        """Newest persisted session in this project's session dir, if any.

        ``--session-dir`` only changes *where* pi stores sessions: every spawn
        still starts a brand-new one.  Without an explicit resume a child that
        was reaped, evicted, crashed or lost to a hub restart came back empty,
        which is what made the screen look like "refresh and the history is
        gone".  Reopening the last file keeps the process table a cache and the
        session file the source of truth.
        """
        directory = self._session_dir(project_id)
        try:
            candidates = [path for path in directory.glob("*.jsonl")
                          if path.is_file() and path.stat().st_size > 0]
            if not candidates:
                return None
            return max(candidates,
                       key=lambda path: (path.stat().st_mtime, path.name))
        except OSError:
            return None

    def _spawn_command(self, project_id: str, *,
                       resume: Path | None = None) -> list[str]:
        cfg = self.cfg
        command = self.command_argv()
        command += ["--mode", "rpc"]
        session_dir = self._session_dir(project_id)
        session_dir.mkdir(parents=True, exist_ok=True)
        command += ["--session-dir", str(session_dir)]
        if resume is not None:
            command += ["--session", str(resume)]
        provider = str(getattr(cfg, "provider", "") or "").strip()
        model = str(getattr(cfg, "model", "") or "").strip()
        if provider:
            command += ["--provider", provider]
        if model:
            command += ["--model", model]
        command += [str(item) for item in (getattr(cfg, "args", None) or [])]
        return command

    # -- process table ----------------------------------------------------
    def get(self, project_id: str) -> PiProcess | None:
        return self._procs.get(str(project_id))

    async def acquire(self, project_id: str, workspace: Path) -> PiProcess:
        """Return a live process for this project, spawning one if needed."""
        if not self.enabled:
            raise Conflict("pi integration is disabled (config: pi.enabled)")
        project_id = str(project_id)
        lock = self._locks.setdefault(project_id, asyncio.Lock())
        async with lock:
            current = self._procs.get(project_id)
            if current is not None and current.alive:
                current.last_used = time.time()
                return current
            if current is not None:
                await current.close(grace=1.0)
                self._procs.pop(project_id, None)
            await self._make_room()
            cfg = self.cfg
            workspace = Path(workspace)
            if not workspace.is_dir():
                raise NotFound(f"project workspace not found: {workspace}")
            env = {str(k): str(v) for k, v in (getattr(cfg, "env", None) or {}).items()}
            resume = self._resume_target(project_id)
            process = PiProcess(project_id,
                                self._spawn_command(project_id, resume=resume),
                                workspace, env, self.on_record, logger=self.log,
                                resumed_from=resume)
            timeout = float(getattr(cfg, "startup_timeout_s", 20.0) or 20.0)
            try:
                await process.start(timeout=timeout)
            except Exception:
                if resume is None:
                    raise
                # One unreadable/foreign session file must not brick the whole
                # project screen: log it and come up with a fresh session.
                self.log.warning("pi rpc could not resume %s for %s; starting "
                                 "a fresh session", resume, project_id,
                                 exc_info=True)
                process = PiProcess(project_id,
                                    self._spawn_command(project_id),
                                    workspace, env, self.on_record,
                                    logger=self.log)
                await process.start(timeout=timeout)
            self._procs[project_id] = process
            self.log.info("pi rpc started for %s (pid=%s, resumed_from=%s)",
                          project_id, process.pid,
                          process.resumed_from or "-")
            return process

    async def _make_room(self) -> None:
        limit = int(getattr(self.cfg, "max_processes", 4) or 4)
        if len(self._procs) < max(1, limit):
            return
        idle = sorted(self._procs.values(), key=lambda proc: proc.last_used)
        evicted = idle[0]
        self.log.info("pi rpc evicting idle process for %s", evicted.project_id)
        await evicted.close(grace=2.0)
        self._procs.pop(evicted.project_id, None)

    async def command(self, project_id: str, workspace: Path, command: dict,
                      *, timeout: float | None = None) -> dict:
        process = await self.acquire(project_id, workspace)
        cfg = self.cfg
        wait = float(timeout if timeout is not None
                     else getattr(cfg, "command_timeout_s", 120.0) or 120.0)
        response = await process.send(command, timeout=wait)
        if response.get("success") is False:
            raise BadRequest(
                f"pi {response.get('command') or command.get('type')} failed: "
                f"{response.get('error') or 'unknown error'}")
        return response

    async def send_raw(self, project_id: str, workspace: Path,
                       record: dict) -> None:
        process = await self.acquire(project_id, workspace)
        await process.send_raw(record)

    async def stop(self, project_id: str) -> dict:
        process = self._procs.pop(str(project_id), None)
        if process is None:
            return {"project_id": str(project_id), "stopped": False}
        await process.close(grace=5.0)
        return {"project_id": str(project_id), "stopped": True,
                "exit_code": process.exit_code}

    async def stop_all(self) -> None:
        self._stop_reaper()
        for project_id in list(self._procs):
            try:
                await self.stop(project_id)
            except Exception:  # pragma: no cover - shutdown best effort
                self.log.debug("pi stop failed for %s", project_id,
                               exc_info=True)

    # -- idle reaping -----------------------------------------------------
    def start_reaper(self) -> None:
        if not self.enabled or self._reaper is not None:
            return
        self._reaper = asyncio.create_task(self._reap_loop(),
                                           name="pi-reaper")

    def _stop_reaper(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(30.0)
            try:
                await self.reap_idle()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - reaper must keep running
                self.log.debug("pi reap failed", exc_info=True)

    async def reap_idle(self, *, now: float | None = None) -> list[str]:
        ttl = float(getattr(self.cfg, "session_ttl_s", 1800.0) or 0.0)
        if ttl <= 0:
            return []
        now = time.time() if now is None else now
        reaped: list[str] = []
        for project_id, process in list(self._procs.items()):
            if not process.alive or process.busy:
                # A turn is in flight: keep the child alive even if the model
                # has been silent for a while (long tool call, slow provider).
                continue
            if now - process.last_used >= ttl:
                await process.close(grace=2.0)
                self._procs.pop(project_id, None)
                reaped.append(project_id)
        if reaped:
            self.log.info("pi rpc reaped idle process(es): %s",
                          ", ".join(reaped))
        return reaped

    def process_count(self) -> int:
        """Number of live pi children (public probe for units/health)."""
        return sum(1 for process in self._procs.values() if process.alive)

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "available": self.available() if self.enabled else False,
            "command": self.command_argv(),
            "max_processes": int(getattr(self.cfg, "max_processes", 4) or 4),
            "processes": [process.status()
                          for process in self._procs.values()],
        }


__all__ = ["PiProcess", "PiRuntime", "MAX_RECORD_BYTES"]
