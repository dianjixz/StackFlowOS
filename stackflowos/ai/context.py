"""Context-window budgeting and trimming.

Providers call :func:`trim_messages` before every request.  The estimator is the
same conservative ``chars/3`` heuristic used for budgets (no tokenizer
dependency); trimming keeps the system prompt and the newest message, drops the
oldest history first, clips oversized tool results, and reports what happened so
the caller can emit ``llm.context.trimmed``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .telemetry import (CHARS_PER_TOKEN, clip_text_to_tokens,
                        estimate_messages_tokens, estimate_tokens)

#: Never trim below this even if the configured window is tiny.
MIN_CONTEXT_TOKENS = 256
#: Individual content clips applied before dropping whole messages.  These are
#: token budgets: the character cuts are derived from the shared estimator so
#: a content clip and the token count reported for it cannot disagree.  The
#: ``*_CHARS`` names are kept for callers/tests that referenced them.
TOOL_RESULT_TOKENS = 2_667        # ≈ 8 000 chars under the shared heuristic
MESSAGE_TOKENS = 5_334            # ≈ 16 000 chars
TOOL_RESULT_CHARS = TOOL_RESULT_TOKENS * CHARS_PER_TOKEN
MESSAGE_CHARS = MESSAGE_TOKENS * CHARS_PER_TOKEN


@dataclass
class TrimResult:
    messages: list[dict]
    dropped: int = 0
    clipped: int = 0
    tokens_before: int = 0
    tokens_after: int = 0
    limit: int = 0
    #: True when even after trimming the prompt might exceed the window.
    over_limit: bool = False
    details: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.dropped or self.clipped)

    def event_data(self) -> dict:
        return {
            "dropped": self.dropped,
            "clipped": self.clipped,
            "tokens_before": self.tokens_before,
            "tokens_after": self.tokens_after,
            "limit": self.limit,
            "over_limit": self.over_limit,
        }


def estimate_tools_tokens(tools: Any) -> int:
    """Estimate the prompt cost of a native tool schema list."""
    if not tools:
        return 0
    try:
        text = json.dumps(tools, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(tools)
    return estimate_tokens(text)


def _estimate(messages: list[dict], tools_tokens: int = 0) -> int:
    return estimate_messages_tokens(messages) + max(0, int(tools_tokens or 0))


def _clip_content(message: dict) -> bool:
    content = message.get("content")
    limit_tokens = (TOOL_RESULT_TOKENS if message.get("role") == "tool"
                    else MESSAGE_TOKENS)
    if not isinstance(content, str) or estimate_tokens(content) <= limit_tokens:
        return False
    suffix = f"\n…[已截断，原长 {len(content)} 字符]"
    message["content"] = clip_text_to_tokens(content, limit_tokens,
                                             suffix=suffix)
    return True


def trim_messages(messages: list[dict], limit: int, *,
                  tools: Any = None,
                  reserve_tokens: int = 0) -> TrimResult:
    """Return a copy of ``messages`` that fits the context token budget.

    ``limit`` is ``llm.max_context_tokens``; ``reserve_tokens`` leaves room for
    the completion.  A system message at index 0 and the newest message are
    always retained.  Tool-result messages lose their oldest siblings first.
    """
    original = [dict(item) if isinstance(item, dict) else item
                for item in (messages or [])]
    tools_tokens = estimate_tools_tokens(tools)
    tokens_before = _estimate(original, tools_tokens)
    window = max(MIN_CONTEXT_TOKENS, int(limit or 0))
    budget = max(MIN_CONTEXT_TOKENS, window - max(0, int(reserve_tokens or 0)))
    result = TrimResult(messages=original, tokens_before=tokens_before,
                        limit=window)
    if limit <= 0:
        result.tokens_after = tokens_before
        return result

    # 1) Clip individual oversized content (tool results are the usual culprit).
    for message in original:
        if isinstance(message, dict) and _clip_content(message):
            result.clipped += 1

    def size() -> int:
        return _estimate(original, tools_tokens)

    # 2) Drop the oldest non-system messages.  Keep at least system + newest.
    #    Removals always take a whole group: an ``assistant`` with ``tool_calls``
    #    plus every ``tool`` response it owns (a half group is a 400 from the
    #    gateway).
    while size() > budget and len(original) > 2:
        index = 1
        message = original[index]
        if isinstance(message, dict) and message.get("role") == "tool":
            # Leading orphan results: their call was already dropped earlier.
            removed = 1
            while index + removed < len(original) \
                    and isinstance(original[index + removed], dict) \
                    and original[index + removed].get("role") == "tool":
                removed += 1
        elif (isinstance(message, dict)
                and message.get("role") == "assistant"
                and message.get("tool_calls")):
            removed = 1
            while index + removed < len(original) \
                    and isinstance(original[index + removed], dict) \
                    and original[index + removed].get("role") == "tool":
                removed += 1
        else:
            removed = 1
        del original[index:index + removed]
        result.dropped += removed
    result.over_limit = size() > budget

    # 3) Last resort: shrink the system prompt / newest message.
    if result.over_limit and original:
        for index in (0, len(original) - 1):
            content = original[index].get("content")
            if isinstance(content, str) and len(content) > 600:
                original[index]["content"] = content[:600] + "…[上下文已压缩]"
                result.clipped += 1
        result.over_limit = size() > budget

    result.tokens_after = size()
    return result


def sanitize_tool_sequence(messages: list[dict]) -> tuple[list[dict], int]:
    """Drop dangling ``tool`` messages and unmatched ``tool_calls`` entries.

    OpenAI-compatible gateways reject the *whole request* with 400 when a
    ``tool`` message has no preceding ``tool_calls`` (or when a call has no
    response): "Messages with role 'tool' must be a response to a preceding
    message with 'tool_calls'".  Trimming, compaction and history restore can
    all cut a pair in half, so every provider call is sanitised here.

    Returns ``(messages, dropped)`` where ``dropped`` counts dangling results
    removed plus unmatched calls trimmed; new message dicts are returned and the
    input list/dicts are not mutated.
    """
    out: list[dict] = []
    dropped = 0
    pending: set[str] = set()
    pending_index: int | None = None

    def close_group() -> None:
        """Remove the calls of the open group that never got a response."""
        nonlocal dropped, pending_index
        if pending and pending_index is not None and pending_index < len(out):
            owner = out[pending_index]
            calls = owner.get("tool_calls") or []
            kept = [call for call in calls
                    if str((call or {}).get("id") or "") not in pending]
            dropped += len(calls) - len(kept)
            if kept:
                owner["tool_calls"] = kept
            else:
                owner.pop("tool_calls", None)
                if not str(owner.get("content") or "").strip():
                    # Nothing left to say: the whole turn message goes, but it
                    # is not counted twice (the call above already was).
                    out.pop(pending_index)
        pending.clear()
        pending_index = None

    for raw in messages or []:
        if not isinstance(raw, dict):  # pragma: no cover - caller contract
            continue
        message = dict(raw)
        role = str(message.get("role") or "")
        if role == "tool":
            call_id = str(message.get("tool_call_id") or "")
            if call_id and call_id in pending:
                pending.discard(call_id)
                out.append(message)
            else:
                dropped += 1          # orphan result: its call is already gone
            continue
        close_group()
        if role == "assistant" and message.get("tool_calls"):
            calls = [dict(call) for call in message["tool_calls"]
                     if isinstance(call, dict)]
            if calls:
                message["tool_calls"] = calls
                pending = {str(call.get("id") or "") for call in calls}
                pending_index = len(out)
            else:
                message.pop("tool_calls", None)
        out.append(message)
    close_group()
    return out, dropped


__all__ = [
    "MESSAGE_CHARS",
    "MESSAGE_TOKENS",
    "MIN_CONTEXT_TOKENS",
    "TOOL_RESULT_CHARS",
    "TOOL_RESULT_TOKENS",
    "TrimResult",
    "estimate_tools_tokens",
    "sanitize_tool_sequence",
    "trim_messages",
]
