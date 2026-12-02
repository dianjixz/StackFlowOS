"""Agent conversation context on SQLite: persist, budget, compact, resume.

Before this module a worker's conversation lived only in ``LLMBrain._history``:
a process restart (crash, kill, hub redeploy) lost every step the agent had
already taken, and the only "context management" was dropping the oldest
messages once the token budget overflowed — no summary, no trace.

The store keeps the conversation in the same SQLite database family the rest of
the system uses (``storage.backend=sqlite``), **append-only**:

* one row per message: ``scope`` (agent id), ``kind`` (message/summary),
  ``role``, ``content`` (the exact message dict), ``tokens``, ``ts``;
* compaction never deletes: it appends a ``summary`` row carrying ``up_to`` —
  the sequence id of the last message the summary covers.  Loading a scope
  therefore returns ``[summary] + messages after up_to``, and the history that
  was folded away stays readable (``rows()``) for audits;
* the token budget is enforced at load time with the same estimator providers
  use (``ai.telemetry``), so what the model sees and what the budget says can
  never disagree.

Concurrency: one :class:`~stackflowos.storage.sqlite_backend.SqliteBackend`
per process (WAL + busy timeout), separate ``scope`` rows per agent, so several
workers can write their own conversations at the same time.

Wiring: ``units/worker.py`` builds one store per worker process and hands it to
``LLMBrain``; ``LLMBrain`` appends every message it adds to its history and
compacts through a model-written summary when the scope crosses
``agents.context_compact_at`` of its budget.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from ..ai.telemetry import estimate_tokens
from ..storage.sqlite_backend import SqliteBackend
from ..util.logging import get_logger

_LOG = get_logger("agents.context")

#: Rows are kept in one namespace; ``scope`` keeps agents apart.
NAMESPACE = "agent_context"
#: Hard cap on one stored message (chars) so a runaway tool result cannot make
#: the database dwarf the conversation it belongs to.
MAX_MESSAGE_CHARS = 40_000


@dataclass(frozen=True)
class ContextStats:
    scope: str
    rows: int
    messages: int
    summaries: int
    tokens: int
    budget: int

    def to_dict(self) -> dict:
        return {
            "scope": self.scope, "rows": self.rows,
            "messages": self.messages, "summaries": self.summaries,
            "tokens": self.tokens, "budget": self.budget,
        }


class AgentContextStore:
    """Append-only per-agent conversation store with summarising compaction."""

    def __init__(self, path: Path | str, *, max_tokens: int = 20_000,
                 compact_at: float = 0.75, keep_tail: int = 6,
                 logger: Any | None = None) -> None:
        self.path = Path(path)
        self.max_tokens = max(512, int(max_tokens or 20_000))
        ratio = float(compact_at or 0.75)
        self.compact_at = min(0.95, max(0.3, ratio))
        self.keep_tail = max(2, int(keep_tail or 6))
        self.log = logger or _LOG
        self._backend = SqliteBackend(self.path)

    # -- write ------------------------------------------------------------
    def append(self, scope: str, message: dict) -> int:
        """Persist one conversation message; returns its row sequence id."""
        return self._append_row(scope, kind="message", message=message)

    def append_summary(self, scope: str, text: str, up_to: int) -> int:
        """Record a compaction: everything up to ``up_to`` is covered by text."""
        return self._append_row(scope, kind="summary",
                                message={"role": "user",
                                         "content": f"早前进度摘要：{text}"},
                                up_to=int(up_to))

    def _append_row(self, scope: str, *, kind: str, message: dict,
                    up_to: int | None = None) -> int:
        payload = dict(message or {})
        text = json.dumps(payload, ensure_ascii=False, default=str)
        if len(text) > MAX_MESSAGE_CHARS:
            payload = {"role": payload.get("role") or "user",
                       "content": text[:MAX_MESSAGE_CHARS]
                       + "…[上下文条目已截断]"}
            text = json.dumps(payload, ensure_ascii=False, default=str)
        row = {
            "scope": str(scope),
            "kind": kind,
            "role": str(payload.get("role") or "user"),
            "message": payload,
            "tokens": estimate_tokens(text),
            "ts": int(time.time() * 1000),
        }
        if up_to is not None:
            row["up_to"] = int(up_to)
        return self._backend.append(NAMESPACE, row)

    # -- read -------------------------------------------------------------
    def rows(self, scope: str, *, limit: int | None = None) -> list[dict]:
        """Every stored row for one scope, oldest first (audit view)."""
        out: list[dict] = []
        for row in self._backend.iter_rows(NAMESPACE):
            if str(row.get("scope")) != str(scope):
                continue
            out.append(row)
            if limit is not None and len(out) >= limit:
                break
        return out

    def _live(self, scope: str) -> tuple[dict | None, list[tuple[int, dict]]]:
        """The active summary (if any) and the message rows not yet folded.

        Returned message tuples carry the row's position in :meth:`rows`, which
        is what ``up_to`` records — the rows themselves are append-only, so a
        position never shifts.
        """
        rows = self.rows(scope)
        summary: dict | None = None
        covered = -1
        for index, row in enumerate(rows):
            if row.get("kind") == "summary":
                if summary is None or index > covered:
                    summary = row
                    covered = int(row.get("up_to") or -1)
        live = [(index, row) for index, row in enumerate(rows)
                if row.get("kind") == "message" and index > covered]
        return summary, live

    def load(self, scope: str, *, max_tokens: int | None = None) -> list[dict]:
        """The conversation the model should see, newest tail within budget.

        Compaction is append-only: the summary row names the position it covers
        (``up_to``) and the folded messages stay in the database for audits.
        """
        budget = int(max_tokens or self.max_tokens)
        summary, live = self._live(scope)
        if summary is None and not live:
            return []
        messages: list[dict] = []
        if summary is not None:
            messages.append(dict(summary.get("message") or {}))
        messages.extend(dict(row.get("message") or {}) for _index, row in live)
        return _trim_to_budget(messages, budget)

    def tokens(self, scope: str) -> int:
        """Tokens in the active (not-yet-summarised) part of the conversation."""
        _summary, live = self._live(scope)
        return sum(int(row.get("tokens") or 0) for _index, row in live)

    def needs_compaction(self, scope: str, *,
                         max_tokens: int | None = None) -> bool:
        """True once the live part crosses ``compact_at`` of the budget."""
        budget = int(max_tokens or self.max_tokens)
        return self.tokens(scope) >= int(budget * self.compact_at)

    def stats(self, scope: str | None = None) -> ContextStats:
        rows = self.rows(scope) if scope is not None else [
            row for row in self._backend.iter_rows(NAMESPACE)]
        messages = [row for row in rows if row.get("kind") == "message"]
        summaries = [row for row in rows if row.get("kind") == "summary"]
        return ContextStats(
            scope=str(scope or "*"),
            rows=len(rows),
            messages=len(messages),
            summaries=len(summaries),
            tokens=sum(int(row.get("tokens") or 0) for row in messages),
            budget=self.max_tokens,
        )

    # -- compaction -------------------------------------------------------
    def compact(self, scope: str,
                summarizer: Callable[[list[dict]], str]) -> dict | None:
        """Fold the oldest live messages into one summary row.

        The messages stay in the database (append-only); the next :meth:`load`
        simply starts after the position the summary covers.  Returns ``None``
        when there is nothing worth compacting.
        """
        summary, live = self._live(scope)
        if len(live) <= self.keep_tail:
            return None
        fold = live[:-self.keep_tail]
        if not fold:
            return None
        payload = [dict(row.get("message") or {}) for _index, row in fold]
        try:
            text = str(summarizer(payload) or "").strip()
        except Exception:  # noqa: BLE001 - compaction must not break the run
            self.log.warning("context compaction summarizer failed", exc_info=True)
            return None
        if not text:
            return None
        previous = str((summary or {}).get("message", {}).get("content") or "")
        if previous.startswith("早前进度摘要："):
            # Chain summaries: the new text must not lose the older one.
            merged = previous[len("早前进度摘要："):].strip()
            if merged:
                text = f"{merged}\n{text}"
        up_to = int(fold[-1][0])
        try:
            seq = self.append_summary(scope, text, up_to=up_to)
        except Exception:  # noqa: BLE001
            self.log.warning("could not persist compaction", exc_info=True)
            return None
        return {"scope": scope, "folded": len(fold), "seq": seq,
                "summary": text, "up_to": up_to}

    # -- lifecycle --------------------------------------------------------
    def close(self) -> None:
        try:
            self._backend.close()
        except Exception:  # pragma: no cover - shutdown best effort
            self.log.debug("context store close failed", exc_info=True)

    def health(self) -> dict:
        try:
            stats = self.stats()
            return {"ok": True, "path": str(self.path),
                    "rows": stats.rows, "tokens": stats.tokens}
        except Exception as exc:  # noqa: BLE001 - health must not raise
            return {"ok": False, "path": str(self.path),
                    "error": f"{type(exc).__name__}: {exc}"}


def _trim_to_budget(messages: list[dict], budget: int) -> list[dict]:
    """Keep the head summary plus the newest messages that fit ``budget``."""
    if not messages:
        return []
    budget = max(256, int(budget))

    def size(message: dict) -> int:
        return estimate_tokens(json.dumps(message, ensure_ascii=False,
                                          default=str))

    if sum(size(message) for message in messages) <= budget:
        return messages
    head = None
    if len(messages) > 1 and str(messages[0].get("content") or "").startswith(
            "早前进度摘要："):
        head, messages = messages[0], messages[1:]
    kept: list[dict] = []
    used = size(head) if head else 0
    for message in reversed(messages):
        # The newest message is always kept: an empty window is worse than a
        # slightly over-budget one.
        if kept and used + size(message) > budget:
            break
        kept.append(message)
        used += size(message)
    kept.reverse()
    return ([head] if head else []) + kept


def iter_scopes(store: AgentContextStore) -> Iterable[str]:
    """Every scope with stored context (diagnostics/CLI)."""
    seen: set[str] = set()
    for row in store._backend.iter_rows(NAMESPACE):  # noqa: SLF001 - owner view
        scope = str(row.get("scope") or "")
        if scope and scope not in seen:
            seen.add(scope)
            yield scope


__all__ = ["AgentContextStore", "ContextStats", "iter_scopes",
           "NAMESPACE", "MAX_MESSAGE_CHARS"]
