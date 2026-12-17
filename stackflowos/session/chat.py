"""The conversation surface of StackFlowOS.

The chat is the primary interface ("首先有一个对话框") but it is not a separate
product: every message is an event in the same append-only log, every action
the assistant takes goes through the same permission broker as a worker, and
the reply stream is SSE-friendly.

Two modes coexist:

* ``mock`` — deterministic intent handling. Useful offline, in tests, and for
  the demo. It still performs real operations (creating a project, spawning a
  lead agent) rather than pretending.
* ``openai`` — an OpenAI-compatible model answers with the live system state
  in its prompt. Tools are only executed when the reply is a well-formed JSON
  action; unknown actions are refused.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..errors import BadRequest, Conflict, NotFound, SfoError
from ..kernel import Context
from ..units.control import ONLINE_STATES, PROBLEM_STATES
from ..util.jsonio import read_json, write_json
from ..util.logging import get_logger
from ..ai.llm import attach_runtime, complete, supports_native_tools
from ..ai.providers import internal_tool_name, provider_tool_name
from ..ai.types import (ToolCall, Usage, coerce_tool_calls,
                        normalize_native_arguments)
from . import chat_context
from .chat_context import ChatSummary
from .operator import (ALIASES, OPERATOR_TOOLS, catalog_text,
                       native_tool_schemas, tool_names)

MAX_HISTORY = 200
#: Hard cap on topics created through :meth:`ChatService.create_thread`.  The
#: automatic fallback topic created when the last live topic is archived or
#: deleted is exempt (soft cap: fallback topics can push the store past
#: ``MAX_THREADS``) so the operator is never left without a writable topic.
MAX_THREADS = 100

#: Migration target for a legacy single-thread ``chat.json`` (and the initial
#: state dir): one topic that keeps the operator's existing history.
DEFAULT_THREAD_ID = "th-default"
DEFAULT_THREAD_TITLE = "历史对话"
#: Auto-title length for a fresh topic's first user message.  This is a total
#: character budget *including* the trailing ellipsis (``_clip`` reserves one
#: char for it), so an auto title is always ``<= AUTO_TITLE_CHARS`` characters.
AUTO_TITLE_CHARS = 28

#: Fallback tool-step budget when no ``operator.max_tool_steps`` is available.
MAX_CHAT_STEPS = 12
#: Identical-call tolerance when no operator.repeat_call_limit is set.
DEFAULT_REPEAT_CALL_LIMIT = 1
#: Wall-clock budget for the whole turn; each provider call has its own timeout,
#: this only stops a slow model from stacking six of them.
CHAT_LOOP_BUDGET_S = 240.0
#: Wall-clock budget used when the operator sets the step cap to 0.  With no
#: step limit the loop still needs a circuit breaker, so it widens from a
#: per-turn budget to one hour rather than running truly forever.
CHAT_LOOP_UNLIMITED_BUDGET_S = 3600.0
#: range() stop value standing in for no step limit.
_UNBOUNDED_STEPS = 10 ** 9

#: Upper bound on one tool result fed back to the model (chars).
TOOL_RESULT_CHARS = 6000

#: Deterministic intents (status/projects/approvals/help) are *lookups*.  A
#: long instruction can mention 状态/进度 in passing ("得靠读状态摘要…"), and
#: routing it to a canned card silently drops the actual request.  Only short,
#: action-free messages are treated as lookups; everything else goes to the
#: model, whose prompt carries the live state.
_LOOKUP_MAX_CHARS = 28
_ACTION_HINT = re.compile(
    r"(下达|派工|派个|创建|新建|建一?个|加一?个|添加|删除|删掉|移除|改成|"
    r"改为|修改|修复|实现|改造|重写|重做|更新|配置|设置|启动|停止|终止|"
    r"执行|跑一下|巡检|部署|提交|合并|回滚|升级|安装|停下|停掉|取消|关闭|"
    r"暂停|恢复|"
    r"\b(create|build|make|add|remove|delete|fix|refactor|update|configure|"
    r"start|stop|run|deploy|install|upgrade)\b)")

#: A message can name one worker ("agent-coder-5", "coder 工人 5", "工人 5")
#: or one task ("t-18").  Answering that with the project-wide card was the
#: 2026-11-26 complaint: "coder 工人 5 在做什么" returned the p-3 dashboard.
#: Role ids that can appear in ``agent-<role>-<n>``.  Kept in sync with
#: ``agents.roles.ROLES`` by tests/test_chat_routing.py: importing the agents
#: package here would drag the whole runtime (brain/runner/supervisor) into the
#: chat module, and the chat is also used in offline mode.
_ROLE_IDS = ("lead", "coder", "tester", "reviewer", "architect",
             "researcher", "aggregator", "assistant")
_AGENT_ID_RE = re.compile("agent-(" + "|".join(_ROLE_IDS) + r")-(\d+)", re.I)
_ROLE_WORD = {
    "coder": "coder", "编码": "coder", "工程师": "coder",
    "tester": "tester", "测试": "tester",
    "reviewer": "reviewer", "评审": "reviewer",
    "lead": "lead", "主管": "lead",
    "architect": "architect", "架构师": "architect",
    "researcher": "researcher", "调研": "researcher",
    "aggregator": "aggregator", "汇总": "aggregator",
    "assistant": "assistant", "助手": "assistant",
}
#: Longest alias first: "测试" must win over a shorter accidental prefix.
_ROLE_ALIAS = "(" + "|".join(sorted(_ROLE_WORD, key=len, reverse=True)) + ")"
#: "测试 3 个用例" is a quantity, not tester #3: refuse numbers followed by a
#: measure word.
_ROLE_NUM_RE = re.compile(
    _ROLE_ALIAS + r"\s*[.·]?\s*(?:工人)?\s*(\d+)"
    r"(?!\s*[名位人条份项款张篇句段页行字台套组批点步下次遍轮个天分秒时])",
    re.I)
_WORKER_NUM_RE = re.compile(r"工人\s*(\d+)")
_TASK_ID_RE = re.compile(r"\bt-(\d+)\b", re.I)

#: Naming a worker/task is a *lookup* only when the sentence asks about it
#: ("t-18 为什么阻塞", "工人 5 在做什么").  An imperative ("工人 5 汇报一下",
#: "把 t-18 交给 tester") must reach the model instead of a detail card.
_DETAIL_CLUE_RE = re.compile(
    r"(在做什么|在干嘛|干什么|干到哪|到哪|在哪|状态|进度|怎么样|怎么办|怎么弄|"
    r"怎么回事|为什么|如何|卡|忙|什么时候|哪里|哪儿|最近|情况|问题|结果|做完|"
    r"完成|第几步|到第|有没有)")

#: Questions addressed to the assistant itself ("你觉得怎么样", "你在做什么").
#: They must reach the model: the status card once answered a personal
#: question with project progress.
_SELF_QUESTION_RE = re.compile(
    r"你(?![们的]).{0,12}(觉得|觉的|感觉|舒服|难受|累|喜欢|在做什么|在干嘛|"
    r"干什么|还好吗|怎么样)")

#: A status *lookup* has to name something in the system.  A bare "怎么样"
#: is a conversational question, not a dashboard request.
_SYSTEM_NOUN_RE = re.compile(
    r"(项目|任务|系统|看板|单元|审批|工人|agent|状态|进度|在跑|运行|"
    r"p-\d+|t-\d+)", re.I)

_STATUS_ZH = {"queued": "排队中", "spawning": "启动中", "working": "工作中",
              "waiting": "等待中", "idle": "空闲", "blocked": "阻塞",
              "failed": "失败", "dead": "已退出", "done": "已完成"}
_TASK_STATUS_ZH = {"todo": "待办", "doing": "进行中", "review": "待审",
                   "blocked": "阻塞", "done": "已完成"}


def _clip(text: str, limit: int) -> str:
    """Trim prompt text at a sentence boundary instead of mid-word.

    The old ``text[:600]`` slice cut the brief mid-token and produced the
    dangling "l" the operator saw.  Prefer the last sentence punctuation inside
    the window, falling back to a clean ellipsis.  ``limit`` is the total
    output budget *including* the ellipsis, so an auto title with
    ``AUTO_TITLE_CHARS`` can never exceed it.
    """
    text = (text or "").strip()
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    # Reserve one character for the appended ellipsis.
    budget = limit - 1
    window = text[:budget]
    cut = max(window.rfind(ch) for ch in "。；！？\n")
    if cut >= budget // 3:
        return window[:cut + 1].rstrip() + "…"
    return window.rstrip() + "…"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _short_args(args: Any, limit: int = 120) -> dict:
    """Model-supplied arguments, clipped for the ``chat.step`` event."""
    out: dict[str, Any] = {}
    for key, value in (args or {}).items():
        if isinstance(value, (int, float, bool)) or value is None:
            out[str(key)] = value
        else:
            out[str(key)] = _clip(str(value), limit)
    return out


def _mid() -> str:
    import uuid
    return "msg-" + uuid.uuid4().hex[:10]


@dataclass
class ChatMessage:
    id: str
    role: str          # user | assistant | system
    text: str
    ts: int
    agent_id: str | None = None
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        out = {"id": self.id, "role": self.role, "text": self.text, "ts": self.ts}
        if self.agent_id:
            out["agent_id"] = self.agent_id
        if self.meta:
            out["meta"] = self.meta
        return out


@dataclass
class ChatThread:
    """One conversation topic: independent transcript, summary and usage."""
    id: str
    title: str = ""
    #: True until the first user message supplies a title (or the user renames
    #: the topic); a legacy topic starts False so history keeps its name.
    title_auto: bool = False
    created_at: int = 0
    updated_at: int = 0
    archived: bool = False
    messages: list[ChatMessage] = field(default_factory=list)
    summary: ChatSummary = field(default_factory=ChatSummary)
    usage: Usage = field(default_factory=Usage)
    #: Compaction is per topic; one turn per topic means this is enough.
    compacting: bool = False

    def to_state(self) -> dict:
        usage: dict = {}
        if self.usage.reported and self.usage.total > 0:
            usage = {"prompt": self.usage.prompt,
                     "completion": self.usage.completion,
                     "total": self.usage.total}
        return {
            "id": self.id,
            "title": self.title,
            "title_auto": bool(self.title_auto),
            "created_at": int(self.created_at or 0),
            "updated_at": int(self.updated_at or 0),
            "archived": bool(self.archived),
            "messages": [message.to_dict() for message in self.messages],
            "summary": self.summary.to_dict(),
            "usage": usage,
        }


@dataclass
class TurnState:
    """Per-reply context stored in a ContextVar (safe across concurrent topics)."""
    thread_id: str
    steps: list[dict] = field(default_factory=list)


_TURN_STATE: contextvars.ContextVar[TurnState | None] = contextvars.ContextVar(
    "sfo_chat_turn", default=None)


def _thread_id() -> str:
    return "th-" + uuid.uuid4().hex[:10]


def _clean_title(value: Any, limit: int = 80) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    return _clip(text, limit)


def _safe_int(value: Any, default: int) -> int:
    """Coerce a persisted integer field, falling back on corrupt data."""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _parse_messages(raw_messages: Any) -> list[ChatMessage]:
    # A corrupt ``messages`` value (or one bad row inside it) must never take
    # the whole topic — or the hub boot — down.
    if not isinstance(raw_messages, list):
        return []
    out: list[ChatMessage] = []
    for raw in raw_messages[-MAX_HISTORY:]:
        if not isinstance(raw, dict):
            continue
        raw_id = raw.get("id")
        raw_role = raw.get("role")
        raw_text = raw.get("text")
        if raw_id is not None and not isinstance(raw_id, str):
            continue
        if raw_role is not None and not isinstance(raw_role, str):
            continue
        if raw_text is not None and not isinstance(raw_text, str):
            continue
        raw_agent = raw.get("agent_id")
        if raw_agent is not None and not isinstance(raw_agent, str):
            raw_agent = str(raw_agent)
        ts = _safe_int(raw.get("ts"), 0)
        out.append(ChatMessage(
            id=raw_id.strip() if isinstance(raw_id, str) and raw_id.strip()
            else _mid(),
            role=raw_role or "assistant",
            text=raw_text or "",
            ts=ts if ts > 0 else _now_ms(),
            agent_id=raw_agent or None,
            meta=raw.get("meta") if isinstance(raw.get("meta"), dict) else {},
        ))
    return out


def _thread_from_state(raw: Any) -> ChatThread | None:
    """Build one topic from a persisted row, or ``None`` when unusable.

    A corrupt row (wrong container types, missing/blank id, invalid usage) is
    skipped so the remaining topics still load; scalar timestamps fall back
    safely instead of raising inside ``int(...)``.
    """
    if not isinstance(raw, dict):
        return None
    raw_id = raw.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        return None
    raw_title = raw.get("title")
    if raw_title is not None and not isinstance(raw_title, str):
        return None
    raw_messages = raw.get("messages")
    if raw_messages is not None and not isinstance(raw_messages, list):
        return None
    raw_summary = raw.get("summary")
    if raw_summary is not None and not isinstance(raw_summary, dict):
        return None
    raw_usage = raw.get("usage")
    if raw_usage is not None and not isinstance(raw_usage, dict):
        return None
    try:
        usage = Usage.from_dict(raw_usage)
    except (TypeError, ValueError, OverflowError):
        return None
    created_at = _safe_int(raw.get("created_at"), 0)
    updated_at = _safe_int(raw.get("updated_at"), 0)
    if created_at <= 0:
        created_at = _now_ms()
    if updated_at <= 0:
        updated_at = created_at
    return ChatThread(
        id=raw_id.strip(),
        title=_clean_title(raw_title),
        title_auto=bool(raw.get("title_auto", False)),
        created_at=created_at,
        updated_at=updated_at,
        archived=bool(raw.get("archived", False)),
        messages=_parse_messages(raw_messages),
        summary=ChatSummary.from_dict(raw_summary),
        usage=usage,
    )


class ChatService:
    def __init__(self, ctx: Context, eventlog, *, app, provider,
                 state_path: Path, logger=None) -> None:
        self.ctx = ctx
        self.eventlog = eventlog
        self.app = app
        self.provider = provider
        self.state_path = Path(state_path)
        self.log = logger or get_logger("chat")
        #: All conversation topics, keyed by id; ``_active_thread_id`` is the
        #: one the operator is looking at (persisted across restarts).
        self._threads: dict[str, ChatThread] = {}
        self._active_thread_id: str = ""
        #: One in-flight reply per topic; different topics can reply at once.
        self._tasks: dict[str, asyncio.Task] = {}
        self._closed = False
        # Share usage/cost/context accounting with every provider instance;
        # app.update_config swaps providers but keeps the same runtime.
        try:
            attach_runtime(provider, app)
        except Exception:  # telemetry must never block chat startup
            self.log.debug("could not attach llm runtime", exc_info=True)

    async def on_config(self, config: Any) -> None:
        """Re-attach after a hot config reload swapped the provider."""
        try:
            attach_runtime(self.provider, self.app)
        except Exception:
            self.log.debug("could not re-attach llm runtime", exc_info=True)

    # -- lifecycle --------------------------------------------------------
    def _quarantine_state(self, reason: BaseException) -> None:
        """Move an unreadable ``chat.json`` aside so startup can continue."""
        stamp = int(time.time())
        target = self.state_path.with_name(
            f"{self.state_path.name}.corrupt-{stamp}")
        suffix = 1
        while target.exists():
            target = self.state_path.with_name(
                f"{self.state_path.name}.corrupt-{stamp}-{suffix}")
            suffix += 1
        try:
            self.state_path.replace(target)
        except OSError:
            self.log.warning(
                "chat state %s is corrupt (%s) and could not be moved aside; "
                "starting fresh", self.state_path, reason, exc_info=True)
            return
        self.log.warning(
            "chat state %s is corrupt (%s); moved to %s and starting fresh",
            self.state_path, reason, target)

    async def start(self) -> None:
        data: Any = None
        readable = False
        try:
            data = read_json(self.state_path, default=None)
            readable = self.state_path.exists()
        except ValueError as exc:
            # A truncated or otherwise unreadable chat.json must never block
            # the hub from booting: keep it for inspection and start clean.
            self._quarantine_state(exc)
        if readable and not isinstance(data, dict):
            self._quarantine_state(ValueError(
                f"chat state root is {type(data).__name__}"))
            data = None
        self._threads = {}
        self._active_thread_id = ""
        raw_threads = data.get("threads") if isinstance(data, dict) else None
        if raw_threads is not None and not isinstance(raw_threads, list):
            self.log.warning(
                "chat state %s has a non-list 'threads' field; ignoring it",
                self.state_path)
            raw_threads = None
        if raw_threads:
            for index, raw in enumerate(raw_threads):
                try:
                    thread = _thread_from_state(raw)
                except Exception:  # noqa: BLE001 - one bad row must not block boot
                    self.log.warning("skipping unreadable chat topic row #%d",
                                     index, exc_info=True)
                    continue
                if thread is None:
                    self.log.warning("skipping invalid chat topic row #%d",
                                     index)
                    continue
                if thread.id in self._threads:
                    self.log.warning("skipping duplicate chat topic id %s",
                                     thread.id)
                    continue
                self._threads[thread.id] = thread
            active = (str(data.get("active_thread_id") or "")
                      if isinstance(data, dict) else "")
            if active in self._threads:
                self._active_thread_id = active
        if not self._threads:
            # A legacy v1 file ({messages, summary}), an old v2 file whose
            # thread rows were all unusable, or a fresh state dir migrates into
            # one topic.  Its title is fixed so the next message cannot rename
            # years of history.
            thread = ChatThread(
                id=DEFAULT_THREAD_ID, title=DEFAULT_THREAD_TITLE,
                title_auto=False, created_at=_now_ms(), updated_at=_now_ms(),
            )
            if isinstance(data, dict):
                thread.summary = ChatSummary.from_state(data)
                thread.messages = _parse_messages(data.get("messages"))
            self._threads[thread.id] = thread
            self._active_thread_id = thread.id
        if not self._active_thread_id or self._active_thread_id not in self._threads:
            self._active_thread_id = self._pick_active_thread()
        if not self._active_thread_id:
            thread = self._new_empty_thread()
            self._threads[thread.id] = thread
            self._active_thread_id = thread.id
        active = self._active_thread()
        # A fresh state dir keeps the old welcome message.  A topic the user
        # deliberately created (or the fresh one replacing the last deleted
        # topic) stays empty and shows the empty state instead.
        if (len(self._threads) == 1 and active.id == DEFAULT_THREAD_ID
                and not active.messages):
            await self._append(ChatMessage(
                id=_mid(), role="assistant", ts=_now_ms(),
                text="我是 StackFlowOS 的系统助手。可以让我创建项目、查看进度、"
                     "处理审批，或者直接问「现在在跑什么」。",
                agent_id="agent-assistant",
            ), active)
        self._save()
        self.log.info("chat ready with %d topics, %d messages in active topic",
                      len(self._threads), len(active.messages))

    async def stop(self) -> None:
        self._closed = True
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._save()

    # -- public API -------------------------------------------------------
    @property
    def _messages(self) -> list[ChatMessage]:
        """Active topic's transcript (kept for older callers and tests)."""
        return self._active_thread().messages

    @_messages.setter
    def _messages(self, value: list[ChatMessage]) -> None:
        self._active_thread().messages = list(value)

    @property
    def _summary(self) -> ChatSummary:
        return self._active_thread().summary

    @_summary.setter
    def _summary(self, value: ChatSummary) -> None:
        self._active_thread().summary = value

    @property
    def _last_usage(self) -> Usage:
        return self._active_thread().usage

    @property
    def active_thread_id(self) -> str:
        return self._active_thread_id

    def _active_thread(self) -> ChatThread:
        thread = self._threads.get(self._active_thread_id)
        if thread is None:
            raise NotFound("no active conversation topic")
        return thread

    def _current_thread(self) -> ChatThread:
        """The topic whose turn is running in this task, else the active one."""
        turn = _TURN_STATE.get()
        if turn is not None:
            thread = self._threads.get(turn.thread_id)
            if thread is not None:
                return thread
        return self._active_thread()

    def _new_empty_thread(self, *, title: str = "") -> ChatThread:
        now = _now_ms()
        clean = _clean_title(title)
        return ChatThread(
            id=_thread_id(), title=clean, title_auto=not bool(clean),
            created_at=now, updated_at=now,
        )

    def _resolve_thread(self, thread_id: Any = None) -> ChatThread:
        key = str(thread_id).strip() if thread_id not in (None, "") else ""
        if not key:
            return self._active_thread()
        thread = self._threads.get(key)
        if thread is None:
            raise NotFound(f"unknown conversation topic: {key}")
        return thread

    def _pick_active_thread(self, *, exclude: set[str] | None = None) -> str:
        skip = exclude or set()
        # Only a live (non-archived) topic can be active: an archived topic is
        # read-only and sending into it raises Conflict.  When every remaining
        # topic is archived the caller creates a fresh empty one instead.
        candidates = [thread for thread in self._threads.values()
                      if thread.id not in skip and not thread.archived]
        if not candidates:
            return ""
        candidates.sort(key=lambda thread: (
            -int(thread.updated_at or 0),
            thread.id,
        ))
        return candidates[0].id

    def _choose_active_after(self, gone_id: str) -> None:
        candidate = self._pick_active_thread(exclude={gone_id})
        if candidate:
            self._active_thread_id = candidate
            return
        # Soft cap: the fallback topic is exempt from MAX_THREADS so archiving
        # or deleting the last live topic always leaves a writable topic; the
        # store may exceed MAX_THREADS if fallback topics are later archived.
        # ``create_thread`` is the hard gate.
        fresh = self._new_empty_thread()
        self._threads[fresh.id] = fresh
        self._active_thread_id = fresh.id

    def _thread_busy(self, thread_id: str) -> bool:
        task = self._tasks.get(thread_id)
        return task is not None and not task.done()

    def _task_done(self, thread_id: str, task: asyncio.Task) -> None:
        if self._tasks.get(thread_id) is task:
            self._tasks.pop(thread_id, None)
        self._emit_threads()

    def _emit_threads(self) -> None:
        try:
            self.eventlog.append("chat.threads", self.threads_state(),
                                 source="sys")
        except Exception:  # noqa: BLE001 - metadata event must never break chat
            self.log.debug("chat threads event failed", exc_info=True)

    # -- topics ------------------------------------------------------------
    def thread_card(self, thread_id: Any = None) -> dict:
        thread = self._resolve_thread(thread_id)
        last = thread.messages[-1].to_dict() if thread.messages else None
        return {
            "id": thread.id,
            "title": thread.title,
            "title_auto": bool(thread.title_auto),
            "created_at": int(thread.created_at or 0),
            "updated_at": int(thread.updated_at or 0),
            "archived": bool(thread.archived),
            "message_count": len(thread.messages),
            "user_turns": sum(1 for message in thread.messages
                              if message.role == "user"),
            "last_message": _clip(str((last or {}).get("text") or ""), 80),
            "busy": self._thread_busy(thread.id),
            "active": thread.id == self._active_thread_id,
        }

    def thread_cards(self) -> list[dict]:
        threads = sorted(
            self._threads.values(),
            key=lambda thread: (
                1 if thread.archived else 0,
                -int(thread.updated_at or 0),
                thread.id,
            ),
        )
        return [self.thread_card(thread.id) for thread in threads]

    def threads_state(self) -> dict:
        return {
            "threads": self.thread_cards(),
            "active_thread_id": self._active_thread_id,
        }

    def create_thread(self, title: str | None = None,
                      *, activate: bool = True) -> ChatThread:
        if len(self._threads) >= MAX_THREADS:
            raise Conflict(
                f"话题数量已达上限（{MAX_THREADS} 个）；请先删除不再需要的话题。",
                detail={"max_threads": MAX_THREADS, "threads": len(self._threads)})
        thread = self._new_empty_thread(title=title or "")
        self._threads[thread.id] = thread
        if activate:
            self._active_thread_id = thread.id
        self._save()
        self._emit_threads()
        return thread

    def activate_thread(self, thread_id: str) -> ChatThread:
        thread = self._resolve_thread(thread_id)
        if self._active_thread_id != thread.id:
            self._active_thread_id = thread.id
            self._save()
            self._emit_threads()
        return thread

    def rename_thread(self, thread_id: str, title: Any) -> ChatThread:
        thread = self._resolve_thread(thread_id)
        clean = _clean_title(title)
        if not clean:
            raise BadRequest("topic title required")
        thread.title = clean
        thread.title_auto = False
        self._save()
        self._emit_threads()
        return thread

    def set_thread_archived(self, thread_id: str,
                            archived: bool = True) -> ChatThread:
        thread = self._resolve_thread(thread_id)
        wanted = bool(archived)
        if thread.archived == wanted:
            return thread
        thread.archived = wanted
        if wanted and self._active_thread_id == thread.id:
            self._choose_active_after(thread.id)
        self._save()
        self._emit_threads()
        return thread

    def delete_thread(self, thread_id: str) -> ChatThread:
        thread = self._resolve_thread(thread_id)
        if self._thread_busy(thread.id):
            raise Conflict("该话题正在回复中，请先停止本轮再删除。")
        was_active = self._active_thread_id == thread.id
        self._threads.pop(thread.id, None)
        if was_active or not self._threads:
            self._choose_active_after(thread.id)
        self._save()
        self._emit_threads()
        return thread

    def history(self, limit: int = 100, thread_id: Any = None) -> list[dict]:
        thread = self._resolve_thread(thread_id)
        return [m.to_dict() for m in thread.messages[-limit:]]

    def context_usage(self, thread_id: Any = None) -> dict:
        """Provider-measured context state for ``/api/state`` and the UI."""
        thread = self._resolve_thread(thread_id)
        llm_cfg = getattr(getattr(self.app, "config", None), "llm", None)
        try:
            limit = int(getattr(llm_cfg, "max_context_tokens", 0) or 0)
        except (TypeError, ValueError):
            limit = 0
        usage = thread.usage
        measured = bool(usage.reported and usage.total > 0)
        summary = thread.summary
        return {
            "context_used": usage.total if measured else None,
            "summary_folded": int(getattr(summary, "folded", 0) or 0),
            "summary_chars": len(getattr(summary, "text", "") or ""),
            "summary_ts": int(getattr(summary, "ts", 0) or 0),
            "context_limit": limit or None,
            "turn": sum(1 for message in thread.messages
                        if message.role == "user"),
            "prompt_tokens": usage.prompt if measured else None,
            "completion_tokens": usage.completion if measured else None,
            "total_tokens": usage.total if measured else None,
            "budget_tokens": limit or None,
            "source": "provider" if measured else "unavailable",
        }

    def _observe_usage(self, result: Any) -> None:
        usage = getattr(result, "usage", None)
        if isinstance(usage, Usage):
            turn = _TURN_STATE.get()
            thread = (self._threads.get(turn.thread_id) if turn is not None
                      else self._current_thread())
            if thread is not None:
                thread.usage = usage

    async def send_user(self, text: str, *, from_: str = "human:operator",
                        thread_id: Any = None) -> dict:
        thread = self._resolve_thread(thread_id)
        text = (text or "").strip()
        if not text:
            raise SfoError("empty message", code="BAD_REQUEST")
        if len(text) > 8000:
            text = text[:8000]
        if thread.archived:
            raise Conflict("该话题已归档；恢复后再发送。")
        if self._thread_busy(thread.id):
            # One turn at a time per topic.  Other topics may reply in
            # parallel; a second send into the same topic gets a clear 409.
            raise Conflict("系统助手正在回复该话题的上一条消息；请等待或先停止本轮。")
        msg = ChatMessage(id=_mid(), role="user", text=text, ts=_now_ms(),
                          meta={"from": from_})
        await self._append(msg, thread)
        task = asyncio.create_task(self._reply(msg, thread.id),
                                   name=f"chat-reply-{thread.id}")
        self._tasks[thread.id] = task
        task.add_done_callback(
            lambda done, tid=thread.id: self._task_done(tid, done))
        self._emit_threads()
        return msg.to_dict()

    def busy(self, thread_id: Any = None) -> bool:
        """True while a reply turn is in flight (one topic, or any)."""
        if thread_id not in (None, ""):
            return self._thread_busy(str(thread_id))
        return any(not task.done() for task in self._tasks.values())

    async def cancel(self, thread_id: Any = None) -> bool:
        """Stop the active topic's reply (or the given topic).  True if cancelled.

        ``_reply`` persists the partial answer (or a short stopped note) as an
        assistant message before re-raising, so the transcript never ends on a
        dangling user turn and the UI's stop button clears the stream.
        """
        key = (str(thread_id).strip() if thread_id not in (None, "")
               else self._active_thread_id)
        task = self._tasks.get(key)
        if task is None or task.done():
            return False
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return True

    # -- reply pipeline ---------------------------------------------------
    async def _reply(self, user_msg: ChatMessage, thread_id: str) -> None:
        thread = self._threads.get(thread_id)
        if self._closed or thread is None:
            return
        turn = TurnState(thread_id=thread_id)
        token = _TURN_STATE.set(turn)
        reply_id = _mid()
        streamed: list[str] = []
        thinking: list[str] = []
        persisted = False

        async def on_delta(delta: dict) -> None:
            if self._closed:
                return
            kind = str(delta.get("type") or "")
            chunk = str(delta.get("text") or "")
            if not chunk:
                return
            if kind == "reasoning":
                # The model's thinking is a side channel: it renders collapsed
                # and must never be counted as (or streamed as) the answer.
                thinking.append(chunk)
                await self._emit_delta(reply_id, chunk, role="reasoning",
                                       thread_id=thread_id)
                return
            if kind != "text":
                return
            streamed.append(chunk)
            await self._emit_delta(reply_id, chunk, role="assistant",
                                   thread_id=thread_id)

        try:
            await self._emit_delta(reply_id, "", role="assistant",
                                   typing=True, thread_id=thread_id)
            try:
                await self._maybe_compact(thread)
                try:
                    answer = await self._compose(user_msg.text, on_delta=on_delta)
                except SfoError as exc:
                    answer = f"这个操作没做成：{exc.message}"
                except Exception as exc:  # never let the chat die
                    self.log.exception("assistant reply failed")
                    answer = f"我这边出了点问题：{exc}"
                if not answer:
                    answer = "我在。"
                streamed_text = "".join(streamed)
                if streamed_text and answer.startswith(streamed_text):
                    remaining = answer[len(streamed_text):]
                    if remaining:
                        await self._stream(remaining, reply_id)
                elif streamed_text and streamed_text.endswith(answer):
                    # A tool step streamed its preamble before the final answer:
                    # the bubble already ends with ``answer``, replaying it would
                    # double it.  (Persist anyway — returning here used to drop
                    # the reply from the transcript, so a refresh made it look
                    # "lost".)
                    pass
                else:
                    await self._stream(answer, reply_id)
                meta: dict = {}
                if turn.steps:
                    meta["tools"] = list(turn.steps)
                reasoning_text = "".join(thinking).strip()
                if reasoning_text:
                    # Keep it with the message so a refresh still shows what the
                    # model thought (collapsed, secondary style) instead of
                    # losing it.
                    meta["reasoning"] = _clip(reasoning_text, 8000)
                await self._append(ChatMessage(
                    id=reply_id, role="assistant", text=answer, ts=_now_ms(),
                    agent_id="agent-assistant", meta=meta,
                ), thread)
                persisted = True
            except asyncio.CancelledError:
                # The operator pressed Stop (or closed the console).  During
                # app shutdown ``_closed`` is set and the history must not
                # change; a user cancel keeps the partial answer and closes the
                # turn with a visible note so a refresh does not look like a
                # lost reply.
                if not self._closed and not persisted:
                    partial = "".join(streamed).rstrip()
                    note = (f"{partial}\n\n（已停止本轮回复）" if partial
                            else "（已停止本轮回复）")
                    meta: dict = {}
                    if turn.steps:
                        meta["tools"] = list(turn.steps)
                    reasoning_text = "".join(thinking).strip()
                    if reasoning_text:
                        meta["reasoning"] = _clip(reasoning_text, 8000)
                    try:
                        await self._append(ChatMessage(
                            id=reply_id, role="assistant", text=note,
                            ts=_now_ms(), agent_id="agent-assistant",
                            meta=meta,
                        ), thread)
                    except Exception:
                        self.log.exception("could not persist stopped reply")
                raise
        finally:
            _TURN_STATE.reset(token)

    async def _stream(self, text: str, message_id: str) -> None:
        # Chunked deltas give the UI a streaming feel without requiring the
        # provider to support token streaming. Chunks are ephemeral events.
        step = 48
        for index in range(0, len(text), step):
            if self._closed:
                return
            await self._emit_delta(message_id, text[index:index + step], role="assistant")
            await asyncio.sleep(0.012)

    async def _emit_delta(self, message_id: str, delta: str, *, role: str,
                          typing: bool = False,
                          thread_id: str | None = None) -> None:
        if thread_id is None:
            turn = _TURN_STATE.get()
            thread_id = (turn.thread_id if turn is not None
                         else self._active_thread_id)
        try:
            self.eventlog.append(
                "chat.delta",
                {"message_id": message_id, "delta": delta, "role": role,
                 "typing": typing, "thread_id": thread_id},
                source="sys",
            )
        except Exception:
            self.log.debug("delta emit failed", exc_info=True)

    async def _append(self, msg: ChatMessage,
                      thread: ChatThread | None = None) -> None:
        thread = thread or self._active_thread()
        thread.messages.append(msg)
        if len(thread.messages) > MAX_HISTORY:
            thread.messages = thread.messages[-MAX_HISTORY:]
        thread.updated_at = max(
            int(thread.updated_at or 0), int(msg.ts or 0), _now_ms())
        if msg.role == "user" and thread.title_auto and not thread.title:
            title = _clip(" ".join(str(msg.text or "").split()), AUTO_TITLE_CHARS)
            if title:
                thread.title = title
            thread.title_auto = False
        self._save()
        try:
            self.eventlog.append("chat.message",
                                 {**msg.to_dict(), "thread_id": thread.id},
                                 source=msg.role)
        except Exception:
            self.log.debug("chat event append failed", exc_info=True)
        self._emit_threads()

    def _save(self) -> None:
        try:
            active = self._active_thread()
            # v2 stores only the topic list (messages and the rolling summary
            # live on each thread).  The old top-level mirror duplicated the
            # active transcript and summary, so dropping it plus writing
            # compact JSON keeps chat.json significantly smaller.
            payload = {
                "version": 2,
                "active_thread_id": active.id,
                "threads": [thread.to_state()
                            for thread in self._threads.values()],
            }
            write_json(self.state_path, payload, compact=True)
        except Exception:
            self.log.exception("could not persist chat history")

    # -- composition ------------------------------------------------------
    async def _compose(self, text: str, *, on_delta: Any = None) -> str:
        intent = self._detect_intent(text)
        if intent == "project_access":
            return await self._do_project_access(text)
        if intent == "attach_project":
            return await self._do_attach_project(text)
        if intent == "create_project":
            return await self._do_create_project(text)
        if intent == "status":
            return self._status_text()
        if intent == "agent_detail":
            return self._agent_detail_text(text)
        if intent == "task_detail":
            return self._task_detail_text(text)
        if intent == "projects":
            return self._projects_text()
        if intent == "approval_action":
            return await self._do_approval_action(text)
        if intent == "approvals":
            return self._approvals_text()
        if intent == "help":
            return self._help_text()
        if self.provider is not None and getattr(self.provider, "name", "") != "mock":
            return await self._llm_reply(text, on_delta=on_delta)
        return self._fallback_text(text)

    def _detect_intent(self, text: str) -> str:
        low = text.lower()
        # A personal question ("你觉得怎么样", "你觉得新建一个项目怎么样") is a
        # conversation: it must reach the model.  Checked first so an opinion
        # phrase can never trigger a real create/attach as a side effect.
        if _SELF_QUESTION_RE.search(text):
            return "chat"
        if re.search(r"(打开|接入|导入|挂载|open|attach|import)", low) and re.search(
                r"(?:~|/)[A-Za-z0-9._~+/@%-]{2,}", text):
            return "attach_project"
        if re.search(r"(允许写|可写|读写|只读|read[- ]?only|read[- ]?write|"
                     r"write access)", low) and re.search(
                r"(项目|project|p-[0-9]+)", low):
            return "project_access"
        if re.search(r"(允许写|可写|读写|只读|read[- ]?only|read[- ]?write|"
                     r"write access)", low):
            for project in self.app.projects.list():
                if project.name and project.name.lower() in low:
                    return "project_access"
        if re.search(r"(创建|新建|开一个|开个|建一个|立项|做一?个|build|create)\s*"
                     r"(一个|个|新的)?\s*(项目)?", low) and re.search(
                         r"(项目|游戏|工具|网站|系统|应用|服务|脚本|报告|调研)", low):
            return "create_project"
        # Naming one worker or one task is a lookup for *that* object; the
        # project-wide card answers a different question.  The sentence has to
        # actually ask about it, or an imperative gets swallowed as a card.
        entity = self._entity_ref(text)
        if (entity and self._looks_like_lookup(text)
                and _DETAIL_CLUE_RE.search(text)):
            return entity
        if re.search(r"(状态|进度|在跑|在做什么|怎么样|如何了|summary|status|progress)", low):
            if not self._looks_like_lookup(text):
                return "chat"
            return "status" if _SYSTEM_NOUN_RE.search(text) else "chat"
        if re.search(r"(项目列表|有哪些项目|projects)", low):
            return "projects" if self._looks_like_lookup(text) else "chat"
        if re.search(r"(apr-[0-9a-f]+)", low) and re.search(
                r"(拒绝|驳回|放行|批准|允许|deny|reject|approve|allow)", low):
            return "approval_action"
        if re.search(r"(审批|权限|pending|approval)", low):
            return "approvals" if self._looks_like_lookup(text) else "chat"
        if re.search(r"(帮助|能做什么|怎么用|help|介绍一下)", low):
            return "help" if self._looks_like_lookup(text) else "chat"
        return "chat"

    def _looks_like_lookup(self, text: str) -> bool:
        """True for short information requests, False for instructions.

        A message that carries an action verb ("下达任务", "改造它") goes to the
        model even if it also contains 状态/进度; a bare "现在的进度怎么样"
        still gets the cheap deterministic answer.
        """
        compact = re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()\[\]【】]+", "",
                         text or "")
        return (len(compact) <= _LOOKUP_MAX_CHARS
                and not _ACTION_HINT.search(text or ""))

    # -- object-level lookups ---------------------------------------------
    def _entity_ref(self, text: str) -> str:
        """Return the detail intent when the sentence names one object."""
        if _TASK_ID_RE.search(text or ""):
            return "task_detail"
        if (_AGENT_ID_RE.search(text or "") or _ROLE_NUM_RE.search(text or "")
                or _WORKER_NUM_RE.search(text or "")):
            return "agent_detail"
        return ""

    def _snapshot(self) -> dict:
        try:
            return self.app.snapshot() or {}
        except Exception:
            return {}

    def _agent_candidates(self, text: str, snap: dict | None = None) -> list[dict]:
        """Every worker the sentence could mean, most explicit match first."""
        agents = (snap if snap is not None else self._snapshot()).get("agents") or []
        by_id = {str(a.get("id")): a for a in agents}
        match = _AGENT_ID_RE.search(text or "")
        if match:
            found = by_id.get(match.group(0).lower()) or by_id.get(
                f"agent-{match.group(1).lower()}-{int(match.group(2))}")
            return [found] if found else []
        match = _ROLE_NUM_RE.search(text or "")
        if match:
            role = _ROLE_WORD.get(match.group(1).lower(), match.group(1).lower())
            found = by_id.get(f"agent-{role}-{int(match.group(2))}")
            return [found] if found else []
        match = _WORKER_NUM_RE.search(text or "")
        if match:
            suffix = f"-{int(match.group(1))}"
            # "工人 5" is only unambiguous when exactly one role has a #5.
            return [a for a in agents if str(a.get("id", "")).endswith(suffix)]
        return []

    def _find_task(self, task_id: str | None):
        if not task_id:
            return None
        try:
            for project in self.app.projects.list():
                for task in self.app.projects.task_list(project_id=project.id):
                    if getattr(task, "id", None) == task_id:
                        return task
        except Exception:
            return None
        return None

    def _project_name(self, project_id: str | None, snap: dict | None = None) -> str:
        for card in (snap if snap is not None else self._snapshot()).get("projects") or []:
            if card.get("id") == project_id:
                return f"{card.get('name')}（`{project_id}`）"
        return f"`{project_id}`" if project_id else "-"

    def _agent_last_words(self, agent_id: str) -> str:
        """The worker's latest chat reply, clipped to one readable line."""
        store = getattr(self.app, "agent_chat", None)
        if store is None:
            return ""
        try:
            messages = store.history(agent_id, limit=8) or []
        except Exception:
            return ""
        for message in reversed(messages):
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            text = str(message.get("text") or "").strip()
            if not text:
                continue
            text = re.sub(r"[*`#]+", "", text)
            text = re.sub(r"\s+", " ", text).strip()
            return _clip(text, 240)
        return ""

    def _agent_detail_text(self, text: str) -> str:
        # One snapshot per render: app.snapshot() rebuilds every project card
        # and tails events/chat, which is too expensive to repeat per line.
        snap = self._snapshot()
        candidates = self._agent_candidates(text, snap)
        if len(candidates) > 1:
            names = "、".join(f"`{a.get('id')}`" for a in candidates[:6])
            return f"有多个在岗 Agent 对得上：{names}；要问哪一个？"
        agent = candidates[0] if candidates else None
        if not agent:
            return self._unknown_agent_text(text, snap)
        agent_id = str(agent.get("id"))
        status = str(agent.get("status") or "")
        heading = (f"**{agent.get('display_name') or agent.get('role') or agent_id}**"
                   f"（`{agent_id}`）· {_STATUS_ZH.get(status, status or '?')}")
        if agent.get("model"):
            heading += f" · {agent.get('model')}"
        lines = [heading]
        task = self._find_task(agent.get("task_id"))
        if task is not None:
            lines.append(f"手上任务：`{task.id}`「{task.title}」"
                         f"· {_TASK_STATUS_ZH.get(task.status, task.status)}"
                         f" · 项目 {self._project_name(getattr(task, 'project_id', None), snap)}")
        if agent.get("error"):
            lines.append(f"结束原因：{str(agent.get('error'))[:160]}")
        pending = [ap for ap in (snap.get("approvals") or [])
                   if ap.get("principal") == agent_id]
        if pending:
            first = pending[0]
            lines.append(f"卡口：{len(pending)} 件审批在等它"
                         f"（`{first.get('id')}` · {first.get('capability')}"
                         f" · {first.get('risk')}）")
        recent = self._agent_last_words(agent_id)
        if recent:
            lines.append(f"它最近说：{recent}")
        return "\n".join(lines)

    def _unknown_agent_text(self, text: str, snap: dict | None = None) -> str:
        agents = (snap if snap is not None else self._snapshot()).get("agents") or []
        active = [a for a in agents
                  if a.get("status") in ("working", "waiting", "blocked")]
        match = (_AGENT_ID_RE.search(text or "") or _ROLE_NUM_RE.search(text or "")
                 or _WORKER_NUM_RE.search(text or ""))
        label = match.group(0) if match else (text or "").strip()[:40]
        if not active:
            return f"没找到 {label}；现在没有在岗 Agent。"
        listing = "、".join(f"`{a.get('id')}`" for a in active[:8])
        return f"没找到 {label}；现在在岗的 Agent：{listing}。"

    def _task_detail_text(self, text: str) -> str:
        match = _TASK_ID_RE.search(text or "")
        task_id = f"t-{int(match.group(1))}" if match else ""
        task = self._find_task(task_id)
        if task is None:
            return (f"没找到任务 `{task_id or text.strip()[:40]}`；"
                    "可以说「项目列表」或「现在的进度怎么样」。")
        lines = [f"`{task.id}`「{task.title}」"
                 f"· {_TASK_STATUS_ZH.get(task.status, task.status)}"
                 f" · 角色 {getattr(task, 'role', None) or '-'}"
                 + (f" · 指派 {task.assignee}" if getattr(task, "assignee", None) else "")
                 + f" · 项目 {self._project_name(getattr(task, 'project_id', None))}"]
        if getattr(task, "error", None):
            lines.append(f"错误：{str(task.error)[:200]}")
        notes = getattr(task, "notes", None) or []
        last_note = notes[-1] if isinstance(notes, list) and notes else None
        note_text = (last_note.get("text") if isinstance(last_note, dict)
                     else last_note)
        if note_text:
            lines.append(f"最近备注：{str(note_text)[:200]}")
        artifacts = getattr(task, "artifacts", None) or []
        if artifacts:
            lines.append(f"产物 {len(artifacts)} 个")
        return "\n".join(lines)

    async def _do_project_access(self, text: str) -> str:
        low = text.lower()
        target = None
        match = re.search(r"(p-[0-9]+)", text)
        if match:
            project_id = match.group(1)
            try:
                target = self.app.projects.get(project_id)
            except SfoError:
                target = None
        if target is None:
            for project in self.app.projects.list():
                if project.name and project.name.lower() in low:
                    target = project
                    break
        if target is None:
            return "请指明要修改读写模式的项目（项目 id 或名称）。"
        if not target.external:
            return f"项目 {target.id} 不是接入的外部目录，读写模式固定。"
        allow = bool(re.search(r"(允许写|可写|读写|read[- ]?write|write access)",
                               low)) and not re.search(r"(只读|read[- ]?only)", low)
        result = await self.app.operator_tool("project.access", {
            "project_id": target.id, "allow_writes": allow,
            # The human said "可写/读写" in this very message: that is the
            # second confirmation the operator layer asks for.
            "confirm": allow,
        }, subject="chat")
        if not result.get("ok"):
            return f"切换失败：{result.get('error') or '未知错误'}"
        return (f"项目 **{target.name}** 已切换为"
                f"{'可写' if allow else '只读'}。")

    async def _do_attach_project(self, text: str) -> str:
        match = re.search(r"((?:~|/)[A-Za-z0-9._~+/@%-]+)", text)
        if not match:
            return "请给出要接入的本地目录绝对路径（例如 /home/you/project）。"
        path = match.group(1).rstrip("，。；;、)")
        allow_writes = bool(re.search(
            r"(可写|读写|允许写|read[- ]?write|\brw\b|\bwrite\b)", text, re.I))
        result = await self.app.operator_tool("project.attach", {
            "path": path,
            "allow_writes": allow_writes,
            # The user named this path in the sentence; echo it as the
            # explicit confirmation instead of trusting the parser alone.
            "confirm": path,
        }, subject="chat")
        if not result.get("ok"):
            return f"接入失败：{result.get('error') or '未知错误'}"
        data = result.get("data") or {}
        mode = ("可写" if data.get("workspace_mode") == "attached-rw" else "只读")
        verb = "已经接入" if data.get("existing") else "已接入"
        return (f"{verb}目录 **{data.get('workspace')}** 作为项目"
                f" **{data.get('name')}**（`{data.get('id')}`，{mode}）。\n"
                "该目录不会被复制或删除；可以让我列出/读取其中的文件，"
                "或为它创建任务、派 Agent。")

    async def _do_create_project(self, text: str) -> str:
        goal = self._extract_goal(text)
        name = goal[:24] + ("…" if len(goal) > 24 else "")
        try:
            card = await self.app.create_project(name=name, goal=goal,
                                                 created_by="human:operator")
        except SfoError as exc:
            return f"项目没建成：{exc.message}（{exc.code}）"
        tasks = card.get("counts") or {}
        total = card.get("total_tasks", sum(tasks.values()) if tasks else 0)
        lead = None
        for agent in card.get("agents") or []:
            if agent.get("role") == "lead":
                lead = agent
                break
        lines = [f"项目 **{card.get('name')}** 已创建（`{card.get('id')}`）。"]
        if total:
            lines.append(f"我先把目标拆成了 {total} 个任务；")
        if lead:
            lines.append(f"主理人 **{lead.get('display_name') or lead.get('id')}** 已上岗，"
                         "会按任务派工人推进。")
        else:
            lines.append("主理人还没上岗，你可以在「Agent」里手动派一个。")
        lines.append("工作面板里能看到实时进度；有风险的动工会弹审批给你。")
        return "\n".join(lines)

    def _extract_goal(self, text: str) -> str:
        cleaned = re.sub(r"^[\s，,。:：-]+", "", text)
        patterns = [
            r"(?:帮我|请|麻烦|给我)?\s*(?:创建|新建|开一个|开个|建一个|立项做|做一?个)\s*"
            r"(?:一个|个|新的)?\s*(?:项目)?\s*[：:，,]?\s*(.+)$",
            r"(?:build|create|make)\s+(?:a|an)?\s*(?:project)?\s*[:\-]?\s*(.+)$",
        ]
        for pattern in patterns:
            match = re.search(pattern, cleaned, re.I)
            if match and match.group(1).strip():
                return match.group(1).strip()
        return cleaned.strip()

    def _status_text(self) -> str:
        try:
            snap = self.app.snapshot()
        except Exception:
            return "我现在读不到系统状态。"
        projects = snap.get("projects") or []
        agents = snap.get("agents") or []
        units = snap.get("units") or []
        approvals = snap.get("approvals") or []
        active = [p for p in projects if p.get("status") in ("active", "review", "degraded")]
        lines = []
        if active:
            lines.append(f"当前有 **{len(active)}** 个项目处于活跃状态：")
            moving = False
            stalled: list[str] = []
            for card in active[:5]:
                counts = card.get("counts") or {}
                doing = counts.get("doing", 0)
                review = counts.get("review", 0)
                done = counts.get("done", 0)
                blocked = counts.get("blocked", 0)
                todo = counts.get("todo", 0)
                total_tasks = done + doing + review + blocked + todo
                percent = f"进度 {card.get('progress', 0)}%"
                if total_tasks:
                    percent += f"（完成 {done}/{total_tasks}）"
                parts = [percent, f"进行中 {doing}",
                         f"待审 {review}"]
                if blocked:
                    parts.append(f"阻塞 {blocked}")
                if todo:
                    parts.append(f"待办 {todo}")
                lines.append(f"- **{card.get('name')}** `{card.get('id')}` · "
                             + " / ".join(parts))
                if doing or review:
                    moving = True
                if blocked and not doing and not review:
                    titles = self._blocked_titles(card.get("id"))
                    stalled.append(f"{card.get('name')}："
                                   + ("、".join(titles[:3]) or "有任务"))
            if any((c.get("counts") or {}).get(key) for c in active
                   for key in ("doing", "review")):
                lines.append("")
                lines.append("（进度按加权计：待审 85%、进行中 45%、其余 0；"
                             "括号里是完成任务数。）")
            if stalled and not moving:
                lines.append("")
                lines.append("⚠ 这些项目现在停着："
                             + "；".join(stalled)
                             + "。没有进行中/待审任务，也没有在岗 Agent 在推进。")
            elif not moving:
                lines.append("")
                lines.append("（没有进行中或待审的任务。）")
        else:
            lines.append("现在没有正在推进的项目。跟我说「创建一个项目：…」就能开工。")
        online_units = [u for u in units
                        if (u.get("state") or u.get("status")) in ONLINE_STATES]
        broken = [u for u in units
                  if (u.get("state") or u.get("status")) in PROBLEM_STATES]
        working = [a for a in agents if a.get("status") in ("working", "waiting")]
        failed = [a for a in agents if a.get("status") in ("failed", "blocked")]
        stuck = f"（失败/阻塞 {len(failed)} 个）" if failed else ""
        lines.append("")
        lines.append(f"在线单元 **{len(online_units)}** 个，在岗 Agent **{len(working)}** 个"
                     f"{stuck}，待审批 **{len(approvals)}** 件。")
        if broken:
            # A count cannot tell the operator *which* service is down, and
            # ``pi.0``/``mcp.0`` have no project of their own to show it in.
            rows = []
            for unit in broken[:6]:
                label = unit.get("unit_id") or unit.get("work_id") or "?"
                state = unit.get("state") or unit.get("status") or "?"
                reason = _clip(str(unit.get("reason") or ""), 40)
                rows.append(f"`{label}`（{state}"
                            + (f"：{reason}" if reason else "") + "）")
            lines.append("异常单元：" + "、".join(rows))
        if approvals:
            lines.append("有操作卡在审批口，切到「审批」就能放行或拒绝。")
        return "\n".join(lines)

    def _blocked_titles(self, project_id: str | None) -> list[str]:
        if not project_id:
            return []
        try:
            tasks = self.app.projects.task_list(project_id=project_id,
                                                status="blocked")
        except Exception:
            return []
        return [str(getattr(task, "title", "") or "")[:40] for task in tasks]

    def _projects_text(self) -> str:
        snap = self.app.snapshot()
        projects = snap.get("projects") or []
        if not projects:
            return "还没有项目。"
        lines = ["项目一览："]
        for card in projects[:12]:
            lines.append(f"- `{card.get('id')}` **{card.get('name')}** · "
                         f"{card.get('status')} · {card.get('progress', 0)}%")
        return "\n".join(lines)

    async def _do_approval_action(self, text: str) -> str:
        match = re.search(r"(apr-[0-9a-z]+)", text, re.IGNORECASE)
        if not match:
            return "请给出要处理的审批 id（形如 `apr-xxxxxxxx`）。"
        request_id = match.group(1)
        low = text.lower()
        decision = "deny" if re.search(r"(拒绝|驳回|deny|reject)", low) else "allow"
        result = await self.app.operator_tool("approval.decide", {
            "request_id": request_id,
            "decision": decision,
            "mode": "once",
            "note": "由系统助手根据对话指令处理",
            # The user quoted this approval id in the sentence.
            "confirm": request_id,
        }, subject="chat")
        if result.get("ok"):
            verb = "拒绝" if decision == "deny" else "放行"
            return f"已{verb}审批 `{request_id}`。"
        return f"处理失败：{result.get('error') or '未知错误'}"

    def _approvals_text(self) -> str:
        snap = self.app.snapshot()
        approvals = snap.get("approvals") or []
        if not approvals:
            return "现在没有待审批的操作。规则可以在「设置 → 安全」里调整。"
        lines = [f"有 **{len(approvals)}** 件操作在等你放行："]
        for ap in approvals[:6]:
            lines.append(f"- `{ap.get('id')}` {ap.get('capability')} · "
                         f"风险 {ap.get('risk')} · {ap.get('principal')}"
                         + (f" · {ap.get('reason')}" if ap.get("reason") else ""))
        lines.append("打开「审批」可以允许一次、允许 1 小时或总是允许。")
        return "\n".join(lines)

    def _help_text(self) -> str:
        return (
            "我能做的事情大致分四类：\n"
            "- **项目**：创建项目、看项目卡片、完成后归档；主理人会拆任务、派工人。\n"
            "- **工人**：按角色（architect/coder/tester/reviewer/researcher）派工；"
            "每个工人是独立进程，任务结束就退出。\n"
            "- **权限**：工人的高风险操作会变成审批请求；你可以放行一次/一小时/永久，"
            "也能在设置里写自动放行规则。\n"
            "- **系统**：查看单元、租约、事件流；切换 ipc/tcp 传输；改模型配置。\n\n"
            "试着说：「创建一个项目：做一个命令行贪吃蛇游戏」或「现在的进度怎么样」。"
        )

    def _fallback_text(self, text: str) -> str:
        return ("我现在是离线模式（没有可用的模型端点），只能处理几类确定的指令："
                "创建/接入项目、查看进度、问某个工人或某个任务在做什么、处理审批。"
                "这些之外的事我做不到，也不会假装做了。"
                "想要更自由的理解与规划，先在设置里配置 OpenAI 兼容端点。")

    # -- rolling summary memory -------------------------------------------
    def _rows(self, thread: ChatThread | None = None) -> list[dict]:
        target = thread or self._current_thread()
        return [message.to_dict() for message in target.messages]

    def memory_state(self, thread_id: Any = None) -> dict:
        thread = (self._current_thread() if thread_id in (None, "")
                  else self._resolve_thread(thread_id))
        rows = self._rows(thread)
        summary = thread.summary
        return {
            "summary_chars": len(summary.text or ""),
            "summary_folded": int(summary.folded or 0),
            "summary_up_to": summary.up_to,
            "live_tokens": chat_context.live_tokens(rows, summary),
            "compact_at_tokens": chat_context.COMPACT_AT_TOKENS,
            "tail_tokens": chat_context.TAIL_TOKENS,
        }

    async def _maybe_compact(self, thread: ChatThread | None = None) -> None:
        # Fold the oldest turns into a model-written summary once the live tail
        # crosses the threshold.  The transcript itself is never rewritten; only
        # what the next request sends changes.
        thread = thread or self._current_thread()
        if thread.compacting:
            return
        provider = self.provider
        if provider is None or getattr(provider, "name", "") == "mock":
            return
        rows = self._rows(thread)
        if not chat_context.needs_compaction(rows, thread.summary):
            return
        fold = chat_context.foldable(rows, thread.summary)
        if not fold:
            return
        thread.compacting = True
        try:
            request = chat_context.summarize_request(
                chat_context.fold_payload(fold))
            result = await complete(provider, request, role="assistant")
            text = (getattr(result, "text", "") or "").strip()
            if not text:
                return
            promoted = chat_context.promote(rows, thread.summary, text)
            if promoted is thread.summary:
                return
            thread.summary = promoted
            self._save()
            self.log.info(
                "chat context compacted %d messages into %d chars (topic %s)",
                promoted.folded, len(promoted.text), thread.id)
            try:
                self.eventlog.append(
                    "chat.compacted",
                    {"folded": promoted.folded,
                     "summary_chars": len(promoted.text),
                     "up_to": promoted.up_to,
                     "thread_id": thread.id},
                    source="sys")
            except Exception:
                self.log.debug("compaction event failed", exc_info=True)
        except Exception:  # noqa: BLE001 - compaction is an optimisation
            self.log.warning("chat context compaction failed", exc_info=True)
        finally:
            thread.compacting = False

    def _prompt_history(self, *, tail_tokens: int = chat_context.TAIL_TOKENS,
                        per_message_chars: int = chat_context.PER_MESSAGE_CHARS,
                        thread: ChatThread | None = None,
                        ) -> list[dict]:
        # Summary plus the newest turns that fit the tail budget.  The previous
        # window (newest 16 messages, 1800 chars each) silently dropped whatever
        # a long session had already established, and told the model nothing.
        target = thread or self._current_thread()
        return chat_context.prompt_messages(
            self._rows(target), target.summary, tail_tokens=tail_tokens,
            per_message_chars=per_message_chars)

    def _chat_context(self, snap: dict) -> dict:
        """A compact, chat-sized view of the live system.

        The full snapshot is dominated by unit/agent metadata; truncating it
        used to cut projects/tasks out of the prompt entirely.
        """
        projects = []
        for card in (snap.get("projects") or [])[:8]:
            project_id = str(card.get("id") or "")
            try:
                tasks = self.app.projects.task_list(project_id=project_id)
            except Exception:
                tasks = []
            projects.append({
                "id": project_id,
                "name": card.get("name"),
                "status": card.get("status"),
                "goal": _clip(str(card.get("goal") or ""), 400),
                "brief": _clip(str(card.get("brief") or ""), 600),
                "progress": card.get("progress"),
                "counts": card.get("counts") or {},
                "current_task": card.get("current_task"),
                "tasks": [
                    {"id": getattr(task, "id", ""),
                     "title": str(getattr(task, "title", ""))[:100],
                     "status": getattr(task, "status", ""),
                     "role": getattr(task, "role", ""),
                     "assignee": getattr(task, "assignee", None)}
                    for task in tasks[:12]
                ],
                "agents": [
                    {"role": agent.get("role"), "status": agent.get("status"),
                     "task_id": agent.get("task_id")}
                    for agent in (card.get("agents") or [])[:8]
                ],
            })
        units = snap.get("units") or []
        # Counts alone cannot answer "pi 在不在" / "哪个单元挂了": the model saw
        # 7/8/0 and had to guess.  Name the units (services first, workers capped)
        # so a service that is not a project agent stays visible.
        named = ([unit for unit in units
                  if (unit.get("tier") or "worker") != "worker"]
                 + [unit for unit in units
                    if (unit.get("tier") or "worker") == "worker"][:8])[:24]
        unit_rows: list[dict] = []
        for unit in named:
            row = {
                "unit_id": str(unit.get("unit_id") or unit.get("work_id") or ""),
                "kind": str(unit.get("kind") or ""),
                "tier": str(unit.get("tier") or "worker"),
                "state": str(unit.get("state") or unit.get("status") or ""),
                "project_id": unit.get("project_id"),
            }
            reason = _clip(str(unit.get("reason") or ""), 80)
            if reason:
                row["reason"] = reason
            processes = (unit.get("meta") or {}).get("processes")
            if processes is not None:
                row["processes"] = processes
            unit_rows.append(row)
        unit_problems = [row for row in unit_rows
                         if row["state"] in PROBLEM_STATES]
        # Active workers, with the last thing each one said: when the operator
        # asks "它现在在做什么" the model needs that content, not just a status.
        active_agents: list[dict] = []
        for agent in (snap.get("agents") or []):
            if agent.get("status") in ("done", "blocked", "failed", "dead"):
                continue
            item = {"id": agent.get("id"), "role": agent.get("role"),
                    "display_name": agent.get("display_name"),
                    "status": agent.get("status"),
                    "model": agent.get("model"),
                    "task_id": agent.get("task_id")}
            recent = self._agent_last_words(str(agent.get("id")))
            if recent:
                item["recent"] = recent[:160]
            active_agents.append(item)
            if len(active_agents) >= 8:
                break
        return {
            "now": _now_ms(),
            "projects": projects,
            "units": {
                "total": len(units),
                "online": sum(
                    1 for unit in units
                    if (unit.get("state") or unit.get("status")) in ONLINE_STATES),
                "by_tier": {
                    tier: sum(1 for unit in units
                              if (unit.get("tier") or "worker") == tier)
                    for tier in ("system", "service", "worker")
                },
                "list": unit_rows,
                "problems": unit_problems,
            },
            "agents": active_agents,
            # Workers that are stopped (blocked/failed) are the ones operators
            # ask about ("工人 5 怎么了"). They are out of ``agents``, so list a
            # short raison d'être separately instead of losing them entirely.
            "stalled_agents": [
                {"id": agent.get("id"), "role": agent.get("role"),
                 "status": agent.get("status"), "task_id": agent.get("task_id"),
                 "error": str(agent.get("error") or "")[:120]}
                for agent in (snap.get("agents") or [])
                if agent.get("status") in ("blocked", "failed")
            ][:8],
            "approvals": [
                {"id": approval.get("id"),
                 "capability": approval.get("capability"),
                 "principal": approval.get("principal"),
                 "risk": approval.get("risk")}
                for approval in (snap.get("approvals") or [])[:10]
            ],
            "config": {
                "provider": (snap.get("config") or {}).get("llm", {}).get("provider"),
                "model": (snap.get("config") or {}).get("llm", {}).get("model"),
            },
        }

    async def _llm_reply(self, text: str, *, on_delta: Any = None) -> str:
        """Model-backed turn: one agent loop, not one blind tool call.

        ``on_delta`` is accepted for the caller's sake but not forwarded to the
        provider; see :meth:`_agent_loop` for why.  The final answer is still
        streamed in chunks by :meth:`_reply`.
        """
        try:
            snap = self.app.snapshot()
        except Exception:
            snap = {}
        native = supports_native_tools(self.provider)
        if native:
            tool_rule = (
                "需要操作时直接调用工具；arguments 直接使用工具参数（扁平字段），"
                "不要包在 {\"args\": ...} 里。可以连续调用多个，每一步都能看到工具返回。"
                "拿到结果后自己判断下一步，直到能给操作员一个结论。"
                "不要编造工具名，也不要用“操作完成”掩盖失败。")
        else:
            tool_rule = (
                "用户通过对话下达指令；需要操作时只输出一个 JSON 对象："
                '{"tool":"工具名","args":{...}}。不要请求审批、不要输出多个 JSON、'
                "不要编造工具名。工具结果会以「工具结果：」消息回给你，"
                "你可以据此继续输出下一个 JSON，或直接用中文作答。")
        system = (
            "你是 StackFlowOS 的系统助手，也是操作员的代理，拥有系统管理权限。"
            "你可以看到最近对话历史和实时系统状态；回答要延续上下文，"
            "引用之前说过的项目/任务时先核对实时状态。"
            + tool_rule
            + "不需要操作时直接用中文回答，简洁、具体，"
            "不要编造状态里没有的事实。若用户要求做某件事而你没有对应工具，"
            "直接说明做不到，并给出最接近的可执行选项。工具参数类型必须符合"
            "目录标注（例如 priority 是整数 0..3）；参数错误会被拒绝，"
            "如实转述错误，不要用“操作完成”掩盖。\n"
            "关于你自己过去做过什么：历史里以「操作失败：」「处理失败：」"
            "「这个操作没做成：」「我这边出了点问题：」开头的内容是系统回显，"
            "按真实结果对待，不要否认、也不要改口说成「我自己编的」；除此之外的"
            "历史叙述都不能当证据，拿不准就说「我记不清」，不要补写自白。"
            "系统状态数字只能来自本轮注入的实时状态或本轮工具返回，"
            "不要复述历史消息里的旧数字。\n"
            "项目 agents 与系统 units 是两套名册：`agents` 只有在项目里干活的工人；"
            "系统级服务（sys.0、llm.0、mcp.0、pi.0 等）只出现在 `units.list` 里，"
            "其 `project_id` 为 null。worker 层为 0 只表示没有项目工人在跑，"
            "不等于系统里没有进程。问某个服务/进程（例如 pi agent）在不在时，"
            "先看本轮注入的 `units.list` 或实调 unit.list，用 unit_id 回答，"
            "不要拿项目 agents 名册当答案。\n\n"
            + catalog_text()
            + "\n\n实时状态（JSON，只包含聊天需要的摘要）："
            + json.dumps(self._chat_context(snap), ensure_ascii=False)
        )
        messages = [{"role": "system", "content": system}]
        history = self._prompt_history()
        # ``tail_messages`` clips a long message to PER_MESSAGE_CHARS, so the
        # old ``history[-1]["content"] != text`` check appended a second copy
        # of any >4000-char user turn.  When the current turn is already the
        # newest live user row, reuse its prompt slot and put the complete
        # original text there: one current-user message, never duplicated.
        rows = self._rows(self._current_thread())
        last_row = rows[-1] if rows else {}
        cleaned = text.strip()
        current_in_history = (
            bool(cleaned)
            and isinstance(last_row, dict)
            and str(last_row.get("role") or "") == "user"
            and str(last_row.get("text") or "").strip() == cleaned
        )
        if (current_in_history and history
                and history[-1].get("role") == "user"):
            history[-1] = {"role": "user", "content": text}
        else:
            history.append({"role": "user", "content": text})
        messages.extend(history)
        return await self._agent_loop(messages, text=text, native=native,
                                      on_delta=on_delta)

    # -- the assistant as a real agent -----------------------------------
    def _loop_max_steps(self) -> int:
        """Steps allowed per turn (``operator.max_tool_steps`` by default).

        ``0`` is the documented "unlimited" value and is returned as-is; the
        caller turns it into :data:`_UNBOUNDED_STEPS` plus a wider wall-clock
        budget instead of clamping it to 1.
        """
        configured = None
        config = getattr(self.app, "config", None)
        operator_cfg = getattr(config, "operator", None)
        if operator_cfg is not None:
            configured = getattr(operator_cfg, "max_tool_steps", None)
        try:
            value = int(getattr(self, "max_steps", configured
                                if configured is not None else MAX_CHAT_STEPS))
        except (TypeError, ValueError):
            value = MAX_CHAT_STEPS
        return 0 if value <= 0 else max(1, min(64, value))

    def _loop_repeat_limit(self) -> int:
        """Identical-call tolerance per turn (operator.repeat_call_limit).

        The guard used to be hard-wired to one repeat, and the operator
        could not tune it; it is now a live config value.  0 switches the
        guard off entirely, and the value is clamped to 0..10 so a typo
        cannot turn one turn into an unbounded retry loop.
        """
        configured = getattr(getattr(self.app, "config", None),
                             "operator", None)
        raw = getattr(self, "repeat_call_limit", None)
        if raw is None and configured is not None:
            raw = getattr(configured, "repeat_call_limit", None)
        try:
            value = int(raw if raw is not None else DEFAULT_REPEAT_CALL_LIMIT)
        except (TypeError, ValueError):
            value = DEFAULT_REPEAT_CALL_LIMIT
        return max(0, min(10, value))

    def _operator_runner(self) -> Any:
        return (getattr(self.app, "operator_tool", None)
                or getattr(self.app, "assistant_tool", None))

    async def _agent_loop(self, messages: list[dict], *, text: str,
                          native: bool, on_delta: Any = None) -> str:
        """Decide → call tool → observe → decide, until the model answers.

        One turn used to allow exactly one tool call, so "先查 t-18 为什么阻塞，
        再把它解阻塞" was impossible: the model had to guess the answer from the
        snapshot.  The loop is bounded twice (``max_steps`` and a wall-clock
        budget) and stops when the model repeats the same call, which is what a
        stuck agent looks like from the outside.

        ``on_delta`` is forwarded per step, but text stops flowing through it as
        soon as the step emits a ``tool_call`` delta: an intermediate "我查一下"
        is useful feedback, the argument stream that follows is noise.  The
        final answer is appended afterwards, and :meth:`_reply` does not replay
        text the bubble already ends with.
        """
        runner = self._operator_runner()
        if runner is None:
            result = await complete(self.provider, messages, role="assistant")
            return (result.text or "").strip() or self._fallback_text(text)
        tools = native_tool_schemas() if native else None
        known = tool_names()
        limit = self._loop_max_steps()
        # limit == 0 means "no step cap"; the wall-clock breaker stays, only
        # widened, so an unlimited turn cannot pin the process forever.
        budget = CHAT_LOOP_BUDGET_S if limit > 0 else CHAT_LOOP_UNLIMITED_BUDGET_S
        stop = limit if limit > 0 else _UNBOUNDED_STEPS
        deadline = time.monotonic() + budget
        last_signature: tuple | None = None
        last_summary = ""
        repeat_limit = self._loop_repeat_limit()
        repeat_count = 0
        last_tool: tuple[str, dict, dict] | None = None
        for step in range(1, stop + 1):
            if self._closed:
                return last_summary or "（会话已关闭）"
            if time.monotonic() > deadline:
                return (last_summary
                        or "（本轮超过了时间预算，先停下；已做的操作都在事件流里。）")
            result = await complete(self.provider, messages, tools=tools,
                                    role="assistant",
                                    on_delta=self._step_stream(on_delta))
            self._observe_usage(result)
            raw = (result.text or "").strip()
            calls = coerce_tool_calls(result.tool_calls)
            if calls:
                plan = []
                for index, call in enumerate(calls):
                    name = internal_tool_name(call.name, known)
                    # Operator arguments come from the native schema (flat
                    # fields); unwrap a legacy {"args": {...}} envelope if the
                    # model mixed the two protocols.
                    spec = OPERATOR_TOOLS.get(ALIASES.get(name, name))
                    args = normalize_native_arguments(
                        call.arguments,
                        spec.args if spec is not None else ())
                    plan.append((call, call.id or f"call-{step}-{index}", name, args))
                signature = tuple((name, json.dumps(args, sort_keys=True,
                                                    ensure_ascii=False, default=str))
                                  for _call, _rid, name, args in plan)
                repeat_count = (repeat_count + 1
                                if signature == last_signature else 0)
                if repeat_limit and repeat_count >= repeat_limit:
                    return self._repeat_notice(last_summary,
                                               repeat_count + 1)
                last_signature = signature
                messages.append({"role": "assistant", "content": raw or "",
                                 "tool_calls": [
                                     {"id": rid, "type": "function",
                                      "function": {
                                          "name": provider_tool_name(call.name),
                                          "arguments": json.dumps(args,
                                                                  ensure_ascii=False,
                                                                  default=str)}}
                                     for call, rid, _name, args in plan]})
                for _call, rid, name, args in plan:
                    content, last_summary = await self._run_tool(
                        runner, name, args, step)
                    last_tool = (name, dict(args), {})
                    try:
                        last_tool = (name, dict(args),
                                     json.loads(content).get("data") or {})
                    except (TypeError, ValueError):
                        pass
                    messages.append({"role": "tool", "tool_call_id": rid,
                                     "content": content})
                continue
            action = _parse_action(raw)
            if action:
                # Text JSON fallback: a model may echo the wire-safe schema
                # spelling (unit_list / shell_exec) instead of the dotted
                # operator tool name.  Translate against the operator
                # catalogue; truly unknown names pass through unchanged so
                # OperatorTools still reports UNKNOWN_TOOL (never silently
                # executed).
                raw_name = str(action.get("tool") or "")
                name = internal_tool_name(raw_name, known)
                args = action.get("args") if isinstance(action.get("args"), dict) else {}
                signature = ((name, json.dumps(args, sort_keys=True,
                                               ensure_ascii=False, default=str)),)
                repeat_count = (repeat_count + 1
                                if signature == last_signature else 0)
                if repeat_limit and repeat_count >= repeat_limit:
                    return self._repeat_notice(last_summary,
                                               repeat_count + 1)
                last_signature = signature
                messages.append({"role": "assistant", "content": raw})
                content, last_summary = await self._run_tool(
                    runner, name, args, step)
                last_tool = (name, dict(args), {})
                try:
                    last_tool = (name, dict(args),
                                 json.loads(content).get("data") or {})
                except (TypeError, ValueError):
                    pass
                # Legacy providers have no ``tool`` role: keep the historical
                # "工具结果" user message so their prompt contract still holds.
                messages.append({"role": "user", "content": f"工具结果：{content}"})
                continue
            return raw or self._fallback_text(text)
        pending = self._pending_after_step_limit(last_tool)
        notice = {
            "truncated": True,
            "reason": "max_tool_steps",
            "steps_used": limit,
            "max_tool_steps": limit,
            "remaining": pending,
            "last_result": _clip(last_summary, 400),
        }
        return (
            f"本轮已达到工具步数上限（{limit} 步），已明确截断；"
            "每一步都写进了事件流（operator.action）。\n"
            f"剩余待办：\n```json\n"
            f"{json.dumps(notice, ensure_ascii=False, indent=2)}\n```\n"
            "直接说「继续」即可从这份剩余待办接着做。\n"
            f"（上限由 operator.max_tool_steps 控制，当前 {limit}；"
            "在「设置 → 助手」里可调，热加载。）")

    @staticmethod
    def _pending_after_step_limit(
            last_tool: tuple[str, dict, dict] | None) -> list[dict]:
        """Turn the last partial result into a concrete resume instruction."""
        if last_tool:
            name, args, data = last_tool
            if name in ("project.read", "fs.read") \
                    and data.get("next_offset") is not None:
                resume = dict(args)
                resume["offset"] = data["next_offset"]
                resume.pop("max_bytes", None)
                return [{
                    "tool": name,
                    "args": resume,
                    "reason": (
                        f"继续读取：已到 {data.get('next_offset')} / "
                        f"{data.get('total_bytes')} 字节"),
                }]
        return [{
            "action": "continue",
            "reason": "处理最后一次工具返回，并完成尚未给出的结论或操作",
        }]

    @staticmethod
    def _step_stream(on_delta: Any) -> Any:
        """Wrap ``on_delta`` so one step's text streams and its tool args do not.

        The provider emits ``text`` and ``tool_call`` deltas interleaved; once a
        tool call starts, the remaining text belongs to the call, not to the
        operator's answer.  A fresh wrapper per step resets that flag.
        """
        if on_delta is None:
            return None
        state = {"tool": False}

        async def forward(delta: dict) -> None:
            kind = str((delta or {}).get("type") or "")
            if kind == "tool_call":
                state["tool"] = True
                return
            if kind not in ("text", "reasoning") or state["tool"]:
                return
            chunk = str((delta or {}).get("text") or "")
            if not chunk:
                return
            result = on_delta({"type": kind, "text": chunk})
            if asyncio.iscoroutine(result):
                await result

        return forward

    @staticmethod
    def _repeat_notice(summary: str, times: int = 2) -> str:
        notice = (
            f"模型在重复同一个调用（连续第 {times} 次），我停下了；"
            "重复执行不会带来新信息。")
        tail = (
            f"（上限由 operator.repeat_call_limit 控制，当前 {times - 1}；"
            "在「设置 → 助手」里可调，0 = 关闭检测。）")
        head = f"{summary}\n\n" if summary else ""
        return head + notice + tail

    async def _run_tool(self, runner: Any, name: str, args: dict,
                        step: int) -> tuple[str, str]:
        """Execute one operator tool and build the text the model reads next."""
        try:
            outcome = await runner(name, dict(args or {}), subject="chat")
        except Exception as exc:  # noqa: BLE001 - a tool must not kill the turn
            self.log.exception("operator tool %s raised", name)
            outcome = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(outcome, dict):
            outcome = {"ok": False, "error": "工具返回了非对象结果"}
        ok = bool(outcome.get("ok"))
        if ok:
            summary = self._explain_tool_result(name, outcome.get("data") or {})
        else:
            summary = f"操作失败：{outcome.get('error') or '未知错误'}"
        await self._emit_step(step, name, args, ok, summary)
        payload: dict[str, Any] = {"ok": ok, "result": summary}
        if not ok:
            payload["error"] = str(outcome.get("error") or "")
            if outcome.get("code"):
                payload["code"] = str(outcome["code"])
            supported = outcome.get("supported")
            if supported:
                payload["supported_tools"] = list(supported)
        elif outcome.get("data"):
            payload["data"] = outcome["data"]
        text = json.dumps(payload, ensure_ascii=False, default=str)
        limit_chars = TOOL_RESULT_CHARS
        operator_cfg = getattr(getattr(self.app, "config", None),
                               "operator", None)
        configured = getattr(operator_cfg, "max_tool_result_chars", None)
        if configured is not None:
            try:
                limit_chars = max(1024, min(1024 * 1024, int(configured)))
            except (TypeError, ValueError):
                pass
        if len(text) > limit_chars:
            text = (text[:limit_chars]
                    + "…[结果已截断；需要细节就再查一次并缩小范围]")
        return text, summary

    async def _emit_step(self, step: int, tool: str, args: dict, ok: bool,
                         summary: str) -> None:
        turn = _TURN_STATE.get()
        if turn is not None:
            turn.steps.append({
                "step": step, "tool": tool, "name": tool,
                # Persisted with the reply as ``meta.tools``: reuse the same
                # args clipping as the live chat.step event so a large
                # argument blob cannot bloat chat.json.
                "args": _short_args(args),
                "state": "done" if ok else "error",
                "summary": _clip(str(summary or ""), 200),
            })
        try:
            self.eventlog.append("chat.step", {
                "step": step, "tool": tool, "ok": ok,
                "args": _short_args(args),
                "summary": _clip(str(summary or ""), 200),
                "thread_id": (turn.thread_id if turn is not None
                              else self._active_thread_id),
            }, source="sys")
        except Exception:  # noqa: BLE001 - telemetry must not break the loop
            self.log.debug("chat step emit failed", exc_info=True)

    def _explain_tool_result(self, tool: str, data: dict) -> str:
        if tool in ("project.delete", "project.remove", "project.purge"):
            return (f"项目 **{data.get('name') or data.get('deleted')}** 已永久删除"
                    + ("，工作区已清空。" if data.get("workspace_purged") else "。"))
        if tool == "project.archive":
            project = data.get("project") or {}
            return (f"项目 **{project.get('name') or project.get('id') or ''}** 已归档，"
                    f"停止 {int(data.get('agents_stopped') or 0)} 个 Agent。")
        if tool == "project.complete":
            return f"项目 **{data.get('name') or data.get('id') or ''}** 已确认完成。"
        if tool in ("project.access", "project.set_mode", "project.set_access",
                    "project.allow_writes"):
            mode = "可写" if data.get("workspace_mode") == "attached-rw" else "只读"
            return f"项目 **{data.get('name')}** 已切换为 {mode}。"
        if tool in ("project.attach", "project.open", "project.import"):
            mode = "只读" if data.get("workspace_mode") == "attached-ro" else "可写"
            return (f"已接入项目 **{data.get('name')}**（`{data.get('id')}`，{mode}），"
                    f"目录：{data.get('workspace')}")
        if tool == "project.create":
            return (f"项目 **{data.get('name')}** 已创建（`{data.get('id')}`），"
                    "主理人会开始拆解和派工。")
        if tool in ("approval.decide", "approval.allow", "approval.approve",
                    "approval.deny", "approval.reject"):
            status = data.get("status") or "完成"
            return f"审批 `{data.get('id') or ''}` 已处理（{status}）。"
        if tool == "agent.spawn":
            return f"已派工：`{data.get('id')}`（{data.get('role')}）。"
        if tool in ("agent.kill", "unit.kill"):
            return "已终止。"
        if tool == "sys.status":
            return data.get("summary") or "已刷新系统状态。"
        if tool in ("config.set", "rule.create", "rule.delete", "rule.update"):
            return "配置已更新（已热加载）。"
        if tool == "task.create":
            return (f"任务 `{data.get('id') or ''}` 已创建："
                    f"{data.get('title') or ''}（{data.get('status') or 'todo'}）。")
        if tool in ("task.update", "task.note"):
            return f"任务 `{data.get('id') or ''}` 已更新。"
        if tool == "task.check":
            return f"任务 `{data.get('id') or ''}` 的验收项已更新。"
        if tool == "task.list":
            tasks = data.get("tasks") or []
            if not tasks:
                return "看板是空的，没有任务。"
            return f"共 {len(tasks)} 个任务：" + "、".join(
                f"{t.get('title')}[{t.get('status')}]" for t in tasks[:20])
        if tool == "project.get":
            return (f"项目 **{data.get('name') or data.get('id')}**"
                    f"（`{data.get('id')}`）· {data.get('status')}"
                    f" · 进度 {data.get('progress', 0)}%")
        if tool == "project.update":
            return f"项目 **{data.get('name') or data.get('id') or ''}** 已更新。"
        if tool == "memory.get":
            value = data.get("value")
            if value in (None, "", {}, []):
                return "这条记忆是空的（没有写过，或已删除）。"
            return "记忆内容：" + json.dumps(value, ensure_ascii=False)[:600]
        if tool == "memory.set":
            return f"已写入项目记忆 `{data.get('key') or ''}`。"
        if tool == "event.query":
            return f"查到 {len(data.get('events') or [])} 条事件。"
        if tool == "autonomy.status":
            dispatches = data.get("dispatches") or []
            findings = data.get("findings") or []
            return (f"自治：{'开启' if data.get('enabled') else '关闭'}"
                    f" · 最近巡检 {len(findings)} 条发现"
                    f" · 已记录派工 {len(dispatches)} 次。")
        if tool == "autonomy.patrol":
            report = data.get("report") if isinstance(data.get("report"), dict) else data
            findings = report.get("findings") or []
            dispatched = report.get("dispatched") or report.get("dispatches") or []
            return (f"已巡检：{len(findings)} 条发现"
                    f"，派工 {len(dispatched)} 个。")
        if tool == "autonomy.configure":
            return "自治策略已更新（已热加载）。"
        if tool == "config.get":
            llm = data.get("llm") or {}
            return (f"当前模型：{llm.get('provider') or '未配置'}"
                    f"/{llm.get('model') or '-'}。")
        if tool == "lease.list":
            return f"活跃租约 {len(data.get('leases') or [])} 个。"
        if tool == "shell.exec":
            command = _clip(str(data.get("command") or ""), 160)
            if data.get("timed_out"):
                status = (f"超时（{data.get('timeout_s')}s），已杀进程组")
            else:
                status = f"退出码 {data.get('exit_code')}"
            lines = [f"`{command}` → {status}"]
            out = _clip(str(data.get("stdout") or "").strip(), 800)
            err = _clip(str(data.get("stderr") or "").strip(), 400)
            if out:
                lines.append("```\n" + out + "\n```")
            if err:
                lines.append(f"stderr：{err}")
            if data.get("truncated"):
                lines.append(f"（输出已截断，丢弃 {data.get('dropped_bytes') or 0} 字节）")
            if data.get("sandbox") not in (None, "off"):
                lines.append(f"（sandbox={data.get('sandbox')}）")
            return "\n".join(lines)
        if tool == "agent.list":
            agents = data.get("agents") or []
            return f"Agent {len(agents)} 个：" + "、".join(
                f"{a.get('role')}[{a.get('status')}]" for a in agents[:20])
        if tool == "unit.list":
            units = data.get("units") or []
            filters = data.get("filters") or {}
            scope = " ".join(f"{key}={value}" for key, value in filters.items())
            prefix = f"（筛选 {scope}）" if scope else ""
            if not units:
                return f"没有匹配的单元。{prefix}"
            parts = []
            for unit in units[:24]:
                state = str(unit.get("state") or unit.get("status") or "?")
                label = str(unit.get("unit_id") or unit.get("work_id") or "?")
                kind = str(unit.get("kind") or unit.get("tier") or "?")
                item = f"{label}[{kind}/{state}]"
                reason = _clip(str(unit.get("reason") or ""), 60)
                if reason:
                    item += f"（{reason}）"
                parts.append(item)
            return f"在线单元 {len(units)} 个{prefix}：" + "、".join(parts)
        if tool == "rule.list":
            return f"规则 {len(data.get('rules') or [])} 条。"
        if tool == "llm.test":
            ok = bool(data.get("ok", True))
            return (f"模型连接{'正常' if ok else '异常'}："
                    f"{data.get('provider') or '?'}/{data.get('model') or '?'}")
        if tool == "approval.list":
            return f"审批 {len(data.get('approvals') or [])} 条。"
        if tool == "project.files":
            entries = data.get("entries") or []
            names = [f"{item.get('name')}{'/' if item.get('type') == 'dir' else ''}"
                     for item in entries[:40]]
            more = f" 等 {len(entries)} 项" if len(entries) > 40 else ""
            return (f"`{data.get('path') or '.'}` 下的内容："
                    + ("、".join(names) + more if names else "（空）"))
        if tool == "project.read":
            content = str(data.get("content") or "")
            total = data.get("total_bytes")
            offset = data.get("offset")
            next_offset = data.get("next_offset")
            # ``offset`` is optional: a plain read (or an older caller) sends
            # only content/total_bytes, and a paginated one adds both.
            if isinstance(offset, int):
                suffix = (f"；已读 {offset}..{offset + len(content.encode('utf-8'))}"
                          f" / {total} 字节；next_offset={next_offset}")
            else:
                suffix = ""
            return (f"`{data.get('path')}` 的内容（true stat{suffix}）：\n```\n"
                    + content[:1200] + "\n```")
        if tool == "project.list":
            projects = data.get("projects") or []
            if not projects:
                return "现在没有项目。"
            return "项目：" + "、".join(
                f"{p.get('name')}(`{p.get('id')}`)" for p in projects[:20])
        # Honest fallback: the tool did run (``result.ok`` is true), but this
        # layer has no tailored sentence for it.  Say exactly that instead of
        # the old blanket "操作完成", which read as a fake success claim.
        fields = "、".join(list(data)[:6]) if isinstance(data, dict) else ""
        return (f"已执行 `{tool}`，返回字段：{fields or '（无）'}；"
                "没有更具体的摘要。")


def _parse_action(raw: str) -> dict | None:
    if not raw:
        return None
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text.strip())
    try:
        obj = json.loads(text)
    except ValueError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            return None
        try:
            obj = json.loads(match.group(0))
        except ValueError:
            return None
    if isinstance(obj, dict) and isinstance(obj.get("tool"), str):
        args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
        return {"tool": obj["tool"], "args": args}
    return None
