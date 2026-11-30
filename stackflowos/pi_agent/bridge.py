"""Translate pi RPC records into StackFlowOS events.

Two jobs, kept separate from both the process layer and the HTTP layer:

1. **Audit** (posture A): every ``tool_execution_start`` / ``tool_execution_end``
   becomes a durable ``pi.tool.start`` / ``pi.tool.end`` event carrying the
   project id, so an operator can answer "what did pi do in this workspace"
   from the event log alone.  pi's tools are *not* gated by ``approval.0`` --
   that is the explicit trade-off of putting pi behind an operator-only screen.
2. **Projection**: streaming deltas, run boundaries, compaction and extension
   dialogs are re-emitted as ``pi.*`` events.  Types ending in ``.delta`` are
   classified ephemeral by ``EventLog`` (see ``is_transient``), so high-volume
   text never hits the durable log.

Unknown record types are forwarded as ``pi.event`` unless they are pure
duplicates of the authoritative thread (``message_start``/``message_end``/
``turn_start``/``turn_end``), which the UI re-reads via ``get_messages``.
"""

from __future__ import annotations

import json
from typing import Any

#: Records that only restate the thread the UI already fetches.
_DUPLICATES = frozenset({
    "message_start", "message_end", "turn_start", "turn_end",
    "session", "response",
})

#: Max characters kept for one tool argument/result blob in an audit event.
CLIP_CHARS = 4000


def _clip(value: Any, limit: int = CLIP_CHARS) -> Any:
    """Keep audit events bounded without losing the shape of the data."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"…(+{len(value) - limit})"
    try:
        rendered = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        rendered = str(value)
    if len(rendered) <= limit:
        return value
    return {"_truncated": True, "bytes": len(rendered), "preview": rendered[:limit]}


def _content_text(result: Any) -> str:
    """Flatten a pi tool result's content blocks into one bounded string."""
    if not isinstance(result, dict):
        return _clip(result) if isinstance(result, str) else ""
    blocks = result.get("content")
    if not isinstance(blocks, list):
        return ""
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text") or ""))
    return "\n".join(parts)


def translate(record: dict) -> list[tuple[str, dict]]:
    """Map one pi stdout record to zero or more ``(event_type, data)`` pairs."""
    kind = str(record.get("type") or "")
    if not kind or kind in _DUPLICATES:
        return []

    if kind == "message_update":
        update = record.get("assistantMessageEvent") or {}
        inner = str(update.get("type") or "")
        if inner == "text_delta":
            return [("pi.delta", {"text": str(update.get("delta") or ""),
                                  "content_index": update.get("contentIndex")})]
        if inner == "thinking_delta":
            return [("pi.thinking.delta", {
                "text": str(update.get("delta") or ""),
                "content_index": update.get("contentIndex")})]
        if inner == "toolcall_start":
            return [("pi.toolcall.start", {
                "tool_call_id": update.get("id"),
                "tool_name": update.get("toolName"),
                "content_index": update.get("contentIndex")})]
        if inner == "toolcall_end":
            call = update.get("toolCall") or {}
            return [("pi.toolcall.end", {
                "tool_call_id": call.get("id") or update.get("id"),
                "tool_name": call.get("name") or update.get("toolName"),
                "arguments": _clip(call.get("arguments"))})]
        return []

    if kind == "tool_execution_start":
        return [("pi.tool.start", {
            "tool_call_id": record.get("toolCallId"),
            "tool_name": record.get("toolName"),
            "args": _clip(record.get("args")),
        })]

    if kind == "tool_execution_update":
        return [("pi.tool.delta", {
            "tool_call_id": record.get("toolCallId"),
            "tool_name": record.get("toolName"),
            "partial": _clip(record.get("partialResult")),
        })]

    if kind == "tool_execution_end":
        result = record.get("result")
        return [("pi.tool.end", {
            "tool_call_id": record.get("toolCallId"),
            "tool_name": record.get("toolName"),
            "is_error": bool(record.get("isError")),
            "duration_ms": record.get("durationMs"),
            "output": _clip(_content_text(result)),
        })]

    if kind == "extension_ui_request":
        payload = {key: value for key, value in record.items()
                   if key not in {"type", "id"}}
        payload["request_id"] = record.get("id")
        for key in ("title", "message", "placeholder"):
            if isinstance(payload.get(key), str):
                payload[key] = _clip(payload[key], 500)
        if isinstance(payload.get("options"), list):
            payload["options"] = [_clip(option, 200) for option in payload["options"]]
        return [("pi.ui.request", payload)]

    if kind == "agent_start":
        return [("pi.run.start", {})]
    if kind == "agent_end":
        messages = record.get("messages")
        return [("pi.run.end", {
            "will_retry": bool(record.get("willRetry")),
            "message_count": len(messages) if isinstance(messages, list) else 0,
        })]
    if kind == "agent_settled":
        return [("pi.settled", {"aborted": bool(record.get("aborted"))})]

    if kind in ("compaction_start", "compaction_end"):
        payload = {key: value for key, value in record.items() if key != "type"}
        return [(f"pi.{kind.replace('_', '.')}", payload)]

    return [("pi.event", {"type": kind, "data": _clip(record, 2000)})]


__all__ = ["translate", "CLIP_CHARS"]
