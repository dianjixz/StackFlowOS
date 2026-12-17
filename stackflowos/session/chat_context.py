# Rolling summary memory for the operator chat.
#
# Before this module the chat had no summarising compaction: every request sent
# the last 16 messages clipped to 1800 chars each and forgot everything older,
# while the provider layer hard-trimmed whatever still did not fit.  A long
# session therefore lost its own history without a trace, and nothing in
# chat.json recorded that it had happened.
#
# The contract here mirrors what worker agents already do (agents/context.py and
# ai/llm.py), adapted to the chat state:
#
# * each topic keeps its newest ``MAX_HISTORY`` (200) messages in chat.json so
#   the UI keeps the visible transcript; appending past that trims from the
#   front, and older turns only survive the trim once compaction has folded
#   them into the rolling summary (compaction never rewrites the transcript);
# * once the un-summarised tail crosses COMPACT_AT_TOKENS the oldest turns are
#   folded into one running summary written by the model itself;
# * the prompt is [summary] + newest turns within TAIL_TOKENS;
# * the summary is anchored on a message id (up_to), never on a list index:
#   MAX_HISTORY trims from the front, so an index would point at a different
#   message after the next append.

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from ..ai.telemetry import estimate_tokens

#: Prefix the summary carries in the prompt (same shape worker agents use).
SUMMARY_PREFIX = "早前进度摘要："
#: Tokens of recent turns always sent verbatim.
TAIL_TOKENS = 6000
#: Compact as soon as the un-summarised tail crosses this.
COMPACT_AT_TOKENS = 12000
#: Newest turns never folded, so the work in flight is never paraphrased.
KEEP_TAIL = 8
#: One message may not eat the whole tail budget.
PER_MESSAGE_CHARS = 4000
#: The running summary itself is capped; the oldest detail goes first.
SUMMARY_MAX_CHARS = 6000
#: Upper bound on the transcript handed to the summariser (chars).
SUMMARIZER_MAX_CHARS = 48000

_OMITTED = "…（更早的摘要已省略）"


@dataclass
class ChatSummary:
    #: The model-written summary text, without the prompt prefix.
    text: str = ""
    #: Id of the newest message the summary already covers.
    up_to: str = ""
    #: When it was written (ms since epoch).
    ts: int = 0
    #: How many messages have been folded so far.
    folded: int = 0

    def to_dict(self) -> dict:
        return {"text": self.text, "up_to": self.up_to,
                "ts": self.ts, "folded": self.folded}

    @classmethod
    def from_dict(cls, raw: Any) -> "ChatSummary":
        if not isinstance(raw, dict):
            return cls()
        try:
            folded = int(raw.get("folded") or 0)
        except (TypeError, ValueError):
            folded = 0
        try:
            ts = int(raw.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        return cls(text=str(raw.get("text") or "").strip(),
                   up_to=str(raw.get("up_to") or ""), ts=ts, folded=folded)

    @classmethod
    def from_state(cls, state: Any) -> "ChatSummary":
        # Legacy v1 chat.json is a single topic: {"messages": [...],
        # "summary": {...}}.  Current v2 files store the summary on each thread
        # and no longer mirror it at the top level; pre-summary files have no
        # summary key, which is a valid empty summary.
        if not isinstance(state, dict):
            return cls()
        return cls.from_dict(state.get("summary"))

    def as_message(self) -> dict | None:
        if not self.text:
            return None
        return {"role": "user", "content": SUMMARY_PREFIX + self.text}


def state_payload(messages: list[dict], summary: ChatSummary) -> dict:
    # Legacy v1 state shape ({messages, summary}), kept for migration tooling
    # and round-trip tests.  Current v2 chat.json stores messages and the
    # summary inside each thread; there is no top-level mirror anymore.
    return {"messages": list(messages), "summary": summary.to_dict()}


def _turns(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("role") or "") not in ("user", "assistant"):
            continue
        if not str(row.get("text") or "").strip():
            continue
        out.append(row)
    return out


def _clip(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + "…"


def uncovered(rows: list[dict], summary: ChatSummary) -> list[dict]:
    # Rows newer than the message the summary covers.  The state file trims from
    # the front, so the anchor may be gone: every remaining row is then newer
    # than it, and all of them are returned.
    if not summary.up_to:
        return list(rows or [])
    for index, row in enumerate(rows or []):
        if str((row or {}).get("id") or "") == summary.up_to:
            return list(rows[index + 1:])
    return list(rows or [])


def live_tokens(rows: list[dict], summary: ChatSummary) -> int:
    return sum(estimate_tokens(str(row.get("text") or "")) + 4
               for row in _turns(uncovered(rows, summary)))


def needs_compaction(rows: list[dict], summary: ChatSummary, *,
                     compact_at: int = COMPACT_AT_TOKENS) -> bool:
    return live_tokens(rows, summary) >= max(1, int(compact_at))


def foldable(rows: list[dict], summary: ChatSummary, *,
             keep_tail: int = KEEP_TAIL) -> list[dict]:
    live = _turns(uncovered(rows, summary))
    keep = max(0, int(keep_tail))
    if len(live) <= keep:
        return []
    return live[:len(live) - keep]


def fold_payload(rows: list[dict], *,
                 per_message_chars: int = PER_MESSAGE_CHARS) -> list[dict]:
    return [{"role": str(row.get("role") or ""),
             "content": _clip(str(row.get("text") or "").strip(),
                              per_message_chars)}
            for row in rows or []]


def tail_messages(rows: list[dict], *, tail_tokens: int = TAIL_TOKENS,
                  per_message_chars: int = PER_MESSAGE_CHARS) -> list[dict]:
    kept: list[dict] = []
    used = 0
    for row in reversed(_turns(rows)):
        content = _clip(str(row.get("text") or "").strip(), per_message_chars)
        cost = estimate_tokens(content) + 4
        if kept and used + cost > tail_tokens:
            break
        kept.append({"role": str(row.get("role") or ""), "content": content})
        used += cost
    kept.reverse()
    return kept


def prompt_messages(rows: list[dict], summary: ChatSummary, *,
                    tail_tokens: int = TAIL_TOKENS,
                    per_message_chars: int = PER_MESSAGE_CHARS) -> list[dict]:
    out: list[dict] = []
    head = summary.as_message()
    if head:
        out.append(head)
    out.extend(tail_messages(uncovered(rows, summary),
                             tail_tokens=tail_tokens,
                             per_message_chars=per_message_chars))
    return out


def merge(previous: ChatSummary, text: str) -> str:
    old = (previous.text or "").strip()
    new = (text or "").strip()
    merged = (old + "\n" + new).strip() if old and new else (new or old)
    if len(merged) <= SUMMARY_MAX_CHARS:
        return merged
    keep = max(0, SUMMARY_MAX_CHARS - len(_OMITTED) - 1)
    if keep <= 0:
        return _OMITTED
    return _OMITTED + "\n" + merged[-keep:]


def promote(rows: list[dict], summary: ChatSummary, text: str, *,
            keep_tail: int = KEEP_TAIL) -> ChatSummary:
    # Fold the oldest live turns into the summary.  Returns the same summary
    # object when there is nothing safe to fold, so a caller can detect a no-op
    # with an identity check and never lose the anchor.
    fold = foldable(rows, summary, keep_tail=keep_tail)
    if not fold:
        return summary
    anchor = str(fold[-1].get("id") or "")
    if not anchor:
        return summary
    return ChatSummary(text=merge(summary, text), up_to=anchor,
                       ts=int(time.time() * 1000),
                       folded=int(summary.folded or 0) + len(fold))


def summarize_request(messages: list[dict]) -> list[dict]:
    # The compression prompt: keep the facts a later turn needs to continue,
    # drop the phrasing.  Mirrors ai/llm.py so both summary flavours agree.
    payload = json.dumps(messages, ensure_ascii=False, default=str)
    if len(payload) > SUMMARIZER_MAX_CHARS:
        payload = payload[:SUMMARIZER_MAX_CHARS] + "…[已截断]"
    instruction = (
        "把下面这段系统助手与操作员的对话压缩成一份工作摘要，"
        "供后续对话接着处理。必须保留：操作员的目标与偏好、已经确认的事实"
        "与结论、做过的操作及其结果（项目 id、任务 id、文件路径、命令）、"
        "失败及其原因、仍未完成的事项、后续步骤依赖的关键事实。"
        "不要臆造没有出现过的内容；不超过 600 字。"
    )
    return [{"role": "system", "content": "你是上下文压缩器，只输出摘要正文。"},
            {"role": "user", "content": instruction + "\n\n" + payload}]
