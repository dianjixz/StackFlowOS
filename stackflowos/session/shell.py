"""Operator shell: one bounded command, run for the chat assistant.

The assistant is the operator's proxy (docs/architecture.md §6.4), so it needs
the operator's own shell — but a chat turn is a *request*, not a terminal: the
command must never block the hub, never flood the prompt with megabytes, and
never hand the model the hub's own secrets.

Everything dangerous is therefore explicit here:

* wall-clock timeout (clamped to ``security.shell_max_timeout_s``) and a
  process-group kill, so a wedged child cannot outlive the turn;
* stdout/stderr are read through capped pumps: bytes past the cap are counted
  and discarded, not buffered;
* the child environment is the hub's, minus anything that looks like a secret
  (``*_TOKEN``/``*_KEY``/``PASSWORD``/…) — the operator's shell is not a way to
  print the hub's API keys;
* ``security.allow_shell=false`` keeps the tool switched off entirely.

The caller (``session/operator.py``) audits the call as ``operator.action`` and
clips the result again for the model.
"""

from __future__ import annotations

import asyncio
import os
import signal
import time
from pathlib import Path
from typing import Any

from ..errors import BadRequest
from ..util.redact import is_secret_key

#: Hard ceiling on captured bytes per stream (the model sees far less).
MAX_CAPTURE_BYTES = 200_000
#: Default and hard ceiling for one command, in seconds.
DEFAULT_TIMEOUT_S = 60.0
MAX_TIMEOUT_S = 600.0
#: How long to wait for the pipes after the child exits.
EXIT_GRACE_S = 2.0


def shell_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The child environment, with secret-looking variables removed."""
    source = dict(os.environ if base is None else base)
    return {key: value for key, value in source.items()
            if not is_secret_key(key)}


def clamp_timeout(raw: Any, *, maximum: float = MAX_TIMEOUT_S) -> float:
    """Parse ``timeout_s`` defensively; invalid values are refused loudly."""
    if raw is None or raw == "":
        return min(DEFAULT_TIMEOUT_S, maximum)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise BadRequest("timeout_s must be a number")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise BadRequest("timeout_s must be a number") from None
    if value != value or value in (float("inf"), float("-inf")):  # NaN/inf
        raise BadRequest("timeout_s must be finite")
    if value <= 0:
        raise BadRequest("timeout_s must be positive")
    return min(value, maximum)


class _Pump:
    """Read a subprocess stream up to ``cap`` bytes, then keep draining."""

    def __init__(self, stream: asyncio.StreamReader | None, *,
                 cap: int = MAX_CAPTURE_BYTES) -> None:
        self.stream = stream
        self.cap = max(1, int(cap))
        self.chunks: list[bytes] = []
        self.size = 0
        self.dropped = 0

    async def run(self) -> None:
        stream = self.stream
        if stream is None:
            return
        while True:
            try:
                chunk = await stream.read(65536)
            except (asyncio.IncompleteReadError, ValueError):
                return
            if not chunk:
                return
            room = self.cap - self.size
            if room > 0:
                kept = chunk[:room]
                self.chunks.append(kept)
                self.size += len(kept)
                self.dropped += len(chunk) - len(kept)
            else:
                self.dropped += len(chunk)

    def text(self) -> str:
        return b"".join(self.chunks).decode("utf-8", "replace")


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    """SIGKILL the whole session so descendants cannot survive the timeout."""
    try:
        pgid = os.getpgid(proc.pid)
    except (ProcessLookupError, PermissionError):
        pgid = None
    try:
        if pgid is not None and pgid != os.getpgid(0):
            os.killpg(pgid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):  # pragma: no cover
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def run_shell(command: str, *, cwd: str | Path,
                    timeout_s: float = DEFAULT_TIMEOUT_S,
                    env: dict[str, str] | None = None,
                    max_capture: int = MAX_CAPTURE_BYTES,
                    sandbox: dict | None = None) -> dict:
    """Run one shell command and return a bounded, structured result."""
    text = str(command or "").strip()
    if not text:
        raise BadRequest("command is required")
    workdir = Path(cwd).expanduser()
    if not workdir.is_dir():
        raise BadRequest(f"cwd is not a directory: {workdir}")
    started = time.monotonic()
    plan = sandbox or {}
    sandboxed = str(plan.get("status") or "") == "wrapped"
    spawn = plan.get("command") if sandboxed else text
    kwargs: dict[str, Any] = {
        "cwd": str(workdir),
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": shell_env(env),
        "start_new_session": True,
    }
    if sandboxed and plan.get("preexec") is not None:
        kwargs["preexec_fn"] = plan["preexec"]
    try:
        if sandboxed and plan.get("use_exec"):
            proc = await asyncio.create_subprocess_exec(*spawn, **kwargs)
        else:
            proc = await asyncio.create_subprocess_shell(spawn, **kwargs)
    except OSError as exc:
        raise BadRequest(f"could not start shell: {exc}") from exc
    out = _Pump(proc.stdout, cap=max_capture)
    err = _Pump(proc.stderr, cap=max_capture)
    pumps = [asyncio.create_task(out.run(), name="operator-shell-out"),
             asyncio.create_task(err.run(), name="operator-shell-err")]
    timed_out = False
    try:
        try:
            await asyncio.wait_for(asyncio.gather(*pumps), timeout=timeout_s)
            try:
                await asyncio.wait_for(proc.wait(), timeout=EXIT_GRACE_S)
            except asyncio.TimeoutError:  # pragma: no cover - pipes closed early
                timed_out = True
                _kill_group(proc)
        except asyncio.TimeoutError:
            timed_out = True
            _kill_group(proc)
        except asyncio.CancelledError:
            # A chat turn was stopped/cancelled: kill the whole session before
            # propagating.  The old finally-only path waited for the child to
            # exit on its own, so a ``sleep``/subprocess survived as an orphan
            # long after the stop button was pressed.
            _kill_group(proc)
            raise
    finally:
        for task in pumps:
            if not task.done():
                task.cancel()
        if pumps:
            # Let the cancelled pumps finish reading/raise so no pending-task
            # warnings or half-closed pipes leak out of a cancelled turn.
            await asyncio.gather(*pumps, return_exceptions=True)
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=EXIT_GRACE_S)
            except (asyncio.TimeoutError,
                    asyncio.CancelledError):  # pragma: no cover - hard stop
                pass
    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "command": text,
        "cwd": str(workdir),
        "exit_code": proc.returncode,
        "timed_out": timed_out,
        "timeout_s": round(float(timeout_s), 3),
        "duration_ms": duration_ms,
        "stdout": out.text(),
        "stderr": err.text(),
        "truncated": bool(out.dropped or err.dropped),
        "dropped_bytes": int(out.dropped + err.dropped),
        "sandbox": str(plan.get("mode") or "off") if sandboxed else "off",
        "sandboxed": sandboxed,
    }


__all__ = ["run_shell", "shell_env", "clamp_timeout", "MAX_CAPTURE_BYTES",
           "DEFAULT_TIMEOUT_S", "MAX_TIMEOUT_S"]
