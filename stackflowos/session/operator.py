"""Operator tools for the chat assistant.

The assistant is the human's proxy: commands typed into the chat are operator
intent, so they execute directly instead of parking in the approval queue.
Every call is appended to the event log as ``operator.action`` (arguments are
redacted/truncated), so "the assistant has root" never means "unaudited".

Worker agents keep the approval gate: only the in-hub assistant bypasses it.
This module deliberately depends on ``app`` only by duck typing to avoid a
circular import with :mod:`stackflowos.app`.
"""

from __future__ import annotations

import json
import re
import shlex
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..errors import BadRequest, SfoError
from ..ai.providers import openai_tool_schemas
from ..util.logging import get_logger
from ..util.redact import is_secret_key, redact_text


@dataclass(frozen=True)
class OperatorTool:
    name: str
    capability: str
    description: str
    args: dict


#: The closed set of operations the assistant may perform. If it is not here,
#: the assistant cannot invent it. Keep names stable: the model prompt embeds
#: this catalogue.
OPERATOR_TOOLS: dict[str, OperatorTool] = {
    "sys.status": OperatorTool(
        "sys.status", "data.read", "查看系统/项目/审批/单元摘要", {}),
    "project.list": OperatorTool(
        "project.list", "data.read", "列出项目卡片", {}),
    "project.get": OperatorTool(
        "project.get", "data.read", "读取一个项目", {"project_id": "string"}),
    "project.create": OperatorTool(
        "project.create", "project.create", "创建项目（系统分配工作区）",
        {"name": "string", "goal": "string"}),
    "project.attach": OperatorTool(
        "project.attach", "project.attach",
        "接入已存在的本地目录作为项目（默认只读，不复制/删除该目录；"
        "confirm 必须是目录路径或项目名，由用户提供）",
        {"name": "string?", "path": "string", "goal": "string?",
         "allow_writes": "boolean?", "confirm": "string"}),
    "project.access": OperatorTool(
        "project.access", "project.attach",
        "切换接入目录的读写模式（只读/可写；切可写时 confirm=true）",
        {"project_id": "string", "allow_writes": "boolean",
         "confirm": "boolean?"}),
    "project.update": OperatorTool(
        "project.update", "project.update", "更新项目字段",
        {"project_id": "string", "patch": "object"}),
    "project.archive": OperatorTool(
        "project.archive", "project.archive", "归档项目并停止其 Agent",
        {"project_id": "string"}),
    "project.delete": OperatorTool(
        "project.delete", "project.delete",
        "永久删除项目、任务与工作区（confirm 必须是项目名，由用户提供）",
        {"project_id": "string", "purge_workspace": "boolean?",
         "confirm": "string"}),
    "project.complete": OperatorTool(
        "project.complete", "project.update", "人工确认项目完成",
        {"project_id": "string"}),
    "project.files": OperatorTool(
        "project.files", "data.read", "列出项目工作区文件",
        {"project_id": "string", "path": "string?"}),
    "project.read": OperatorTool(
        "project.read", "data.read",
        "分页读取项目工作区文本文件；按 offset 字节续读，返回真实总字节数",
        {"project_id": "string", "path": "string",
         "offset": "integer?", "limit": "integer?",
         "max_bytes": "integer?"}),
    "shell.exec": OperatorTool(
        "shell.exec", "shell.exec",
        "在受限操作员工作区运行一条白名单命令（cwd 不得越出工作区；"
        "stdout/stderr 截断，超时杀进程组；每次调用都写 logs/operator）",
        {"command": "string", "cwd": "string?", "timeout_s": "number?"}),
    "task.list": OperatorTool(
        "task.list", "data.read", "列出任务",
        {"project_id": "string?"}),
    "task.create": OperatorTool(
        "task.create", "task.manage", "创建任务",
        {"project_id": "string", "title": "string", "description": "string?",
         "role": "string?", "priority": "integer?"}),
    "task.update": OperatorTool(
        "task.update", "task.manage", "更新任务字段/状态",
        {"task_id": "string", "patch": "object"}),
    "task.note": OperatorTool(
        "task.note", "task.manage", "给任务追加备注",
        {"task_id": "string", "text": "string"}),
    "task.check": OperatorTool(
        "task.check", "task.manage", "勾选/新增任务验收项",
        {"task_id": "string", "text": "string?", "item_id": "string?",
         "done": "boolean?"}),
    "agent.list": OperatorTool(
        "agent.list", "data.read", "列出 Agent", {"project_id": "string?"}),
    "agent.spawn": OperatorTool(
        "agent.spawn", "agent.spawn", "派工/拉起 Agent",
        {"role": "string", "project_id": "string?", "task_id": "string?"}),
    "agent.kill": OperatorTool(
        "agent.kill", "agent.kill", "终止 Agent", {"agent_id": "string"}),
    "unit.list": OperatorTool(
        "unit.list", "data.read",
        "列出单元进程（sys/service/worker 全在内）。kind 如 pi/sys/llm/store；"
        "tier 是 system/service/worker；两者可混用",
        {"kind": "string?", "tier": "string?", "project_id": "string?"}),
    "unit.kill": OperatorTool(
        "unit.kill", "unit.control", "终止一个单元", {"work_id": "string"}),
    "approval.list": OperatorTool(
        "approval.list", "data.read", "列出审批",
        {"status": "string?", "project_id": "string?"}),
    "approval.decide": OperatorTool(
        "approval.decide", "approval.decide",
        "放行/拒绝审批（也接受 approval.allow / approval.deny；"
        "confirm 必须是 request_id，由用户提供）",
        {"request_id": "string", "decision": "allow|deny",
         "mode": "once|session|always?", "note": "string?",
         "confirm": "string"}),
    "rule.list": OperatorTool(
        "rule.list", "data.read", "列出放行规则", {}),
    "rule.create": OperatorTool(
        "rule.create", "sys.config", "新增放行/拒绝规则",
        {"effect": "allow|deny", "capability": "string", "principal": "string?",
         "scope": "object?", "risk_max": "string?", "note": "string?"}),
    "rule.delete": OperatorTool(
        "rule.delete", "sys.config", "删除规则", {"rule_id": "string"}),
    "rule.update": OperatorTool(
        "rule.update", "sys.config", "更新规则",
        {"rule_id": "string", "patch": "object"}),
    "config.get": OperatorTool(
        "config.get", "sys.config", "读取系统配置（密钥脱敏）", {}),
    "config.set": OperatorTool(
        "config.set", "sys.config", "修改系统配置",
        {"patch": "object"}),
    "lease.list": OperatorTool(
        "lease.list", "data.read", "列出活跃租约", {}),
    "lease.release": OperatorTool(
        "lease.release", "unit.control", "释放一个租约",
        {"lease_id": "string", "holder": "string?"}),
    "memory.get": OperatorTool(
        "memory.get", "data.read", "读取项目记忆",
        {"project_id": "string", "key": "string"}),
    "memory.set": OperatorTool(
        "memory.set", "data.write", "写入项目记忆",
        {"project_id": "string", "key": "string", "value": "object"}),
    "event.query": OperatorTool(
        "event.query", "data.read", "查询事件流",
        {"since": "integer?", "limit": "integer?", "project_id": "string?",
         "since_ts": "integer?", "until_ts": "integer?",
         "types": "string?", "source": "string?", "agent_id": "string?"}),
    "llm.test": OperatorTool(
        "llm.test", "llm.chat", "测试当前模型连接", {}),
    "autonomy.status": OperatorTool(
        "autonomy.status", "data.read",
        "查看自治闭环：开关、上次巡检、发现、自主派工/审批记录、策略", {}),
    "autonomy.patrol": OperatorTool(
        "autonomy.patrol", "task.manage",
        "立即巡一遍系统并按当前策略自主派工/代理审批（dry_run=true 只巡检不动手）",
        {"dry_run": "boolean?"}),
    "autonomy.configure": OperatorTool(
        "autonomy.configure", "sys.config",
        "调整自治策略（enabled、dispatch_mode、approve_mode、配额、能力白名单等；"
        "confirm 必须是 autonomy 或 true）",
        {"patch": "object", "confirm": "string"}),
}

#: Friendly aliases the model may emit. Unknown names are rejected with the
#: catalogue, never silently executed.
ALIASES: dict[str, str] = {
    "approval.allow": "approval.decide",
    "approval.approve": "approval.decide",
    "approval.accept": "approval.decide",
    "approval.deny": "approval.decide",
    "approval.reject": "approval.decide",
    "project.open": "project.attach",
    "project.set_mode": "project.access",
    "project.set_access": "project.access",
    "project.allow_writes": "project.access",
    "project.import": "project.attach",
    "project.add": "project.attach",
    "project.remove": "project.delete",
    "project.purge": "project.delete",
    "agent.stop": "agent.kill",
    "unit.stop": "unit.kill",
    "task.get": "task.list",
    "autonomy.run": "autonomy.patrol",
    "autonomy.check": "autonomy.patrol",
    "autonomy.scan": "autonomy.patrol",
    "autonomy.policy": "autonomy.configure",
    "autonomy.set": "autonomy.configure",
}


def native_tool_schemas() -> list[dict]:
    """OpenAI-style ``tools`` array for the whole operator catalogue.

    Same specs as :func:`catalog_text`, so a model with native function calling
    sees exactly the tools the JSON protocol advertises.  Names go through
    ``provider_tool_name`` (``unit.list`` -> ``unit_list``); callers map the
    reply back with ``internal_tool_name``.
    """
    return openai_tool_schemas([
        {"name": spec.name, "description": spec.description, "args": spec.args}
        for spec in OPERATOR_TOOLS.values()
    ])


def tool_names() -> frozenset[str]:
    """Every name a model may legally emit, aliases included."""
    return frozenset(OPERATOR_TOOLS) | frozenset(ALIASES)


def catalog_text() -> str:
    """Compact tool catalogue embedded in the assistant system prompt."""
    lines = ["可用操作（tool 必须从这里选，禁止编造）："]
    for name, spec in OPERATOR_TOOLS.items():
        if name in ("approval.decide",):
            continue
        args = ", ".join(k for k in spec.args) or "无"
        lines.append(f"- {name}({args})：{spec.description}")
    lines.append("- approval.decide(request_id, decision=allow|deny, mode?, note?,"
                 " confirm=request_id)"
                 "：放行/拒绝审批；也接受 approval.allow / approval.deny")
    lines.append("")
    lines.append("task.create/task.update 的 priority 是 0..3（0 低、1 普通、2 高、"
                 "3 紧急），也接受 low/normal/high/urgent 这类词。")
    lines.append("")
    lines.append("高危操作必须带 confirm，且 confirm 必须来自用户明确给出的"
                 "路径/项目名/审批 id；缺失时工具会拒绝，不要自行猜测或补全。")
    lines.append("")
    lines.append("你是操作员代理：直接调用工具完成任务，不要请求审批、不要输出多个 JSON。")
    return "\n".join(lines)


#: Words models use for severity; map them onto the task priority ladder.
_PRIORITY_WORDS = {
    "low": 0, "lowest": 0, "低": 0, "较低": 0,
    "normal": 1, "medium": 1, "mid": 1, "中": 1, "普通": 1,
    "high": 2, "高": 2, "较高": 2, "重要": 2,
    "urgent": 3, "critical": 3, "紧急": 3, "最高": 3,
}


def _priority_arg(raw: Any) -> int:
    """Coerce a task priority into the schema's 0..3 ladder.

    The catalogue documents ``integer``, but models routinely emit "high" or
    "medium"; a bare ``int("high")`` turns a recoverable argument slip into a
    ValueError the chat can only echo back.  Known words map onto the ladder;
    unknown values fail with the accepted set instead of a traceback.
    """
    if raw is None or raw == "":
        return 0
    if isinstance(raw, bool):
        raise BadRequest("priority 不接受布尔值，请用 0..3 或 low/normal/high/urgent")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, float) and raw.is_integer():
        value = int(raw)
    elif isinstance(raw, str):
        text = raw.strip().lower()
        if text.isdigit():
            value = int(text)
        elif text in _PRIORITY_WORDS:
            value = _PRIORITY_WORDS[text]
        else:
            raise BadRequest(
                "priority 只能是 0..3，或 low/normal/high/urgent，"
                f"收到 {raw!r}")
    else:
        raise BadRequest(f"priority 类型不合法：{type(raw).__name__}")
    if not 0 <= value <= 3:
        raise BadRequest(f"priority 必须在 0..3，收到 {value}")
    return value


def _redact_args(value: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return "…"
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if is_secret_key(key):
                out[key] = "***"
            else:
                out[key] = _redact_args(item, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact_args(item, depth=depth + 1) for item in value[:20]]
    if isinstance(value, str):
        # Inline rules run before truncation so a cut never leaves half a
        # credential behind (M8, shared with tool previews).
        value = redact_text(value)
        return value if len(value) <= 300 else value[:299] + "…"
    return value


def _redact_data(value: Any, *, depth: int = 0) -> Any:
    """Redact secrets in an audit result without truncating every string.

    ``_redact_args`` is tuned for request arguments (300 chars per string);
    audit results may legitimately contain longer text and are bounded once by
    ``security.audit_max_field_chars`` afterwards.
    """
    if depth > 6:
        return "…"
    if isinstance(value, dict):
        return {key: ("***" if is_secret_key(key)
                      else _redact_data(item, depth=depth + 1))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_data(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _request_id(args: dict) -> str:
    for key in ("request_id", "id", "approval_id", "request"):
        value = args.get(key)
        if value:
            return str(value)
    return ""


def _decision(args: dict) -> str:
    raw = str(args.get("decision") or args.get("action") or "").strip().lower()
    if raw in ("allow", "approve", "approved", "accept", "yes", "允许", "放行"):
        return "allow"
    if raw in ("deny", "denied", "reject", "rejected", "no", "拒绝"):
        return "deny"
    return ""


_DECISION_CONFIRM_WORDS: dict[str, set[str]] = {
    "allow": {"allow", "approve", "approved", "accept", "yes", "允许", "放行"},
    "deny": {"deny", "denied", "reject", "rejected", "no", "拒绝"},
}


def _approval_confirm_ok(confirm: str, request_id: str, decision: str) -> bool:
    """The human must echo the request id (or state the decision) explicitly."""
    if not confirm:
        return False
    if request_id and confirm.lower() == request_id.lower():
        return True
    return confirm.lower() in _DECISION_CONFIRM_WORDS.get(decision, set())


def _audit_limit(security: Any) -> int:
    try:
        value = int(getattr(security, "audit_max_field_chars", 4000) or 4000)
    except (TypeError, ValueError):
        value = 4000
    return max(64, min(value, 65536))


def _audit_redact_enabled(security: Any) -> bool:
    value = getattr(security, "audit_redact", True)
    return bool(value)


def _audit_text(value: Any, limit: int, redact: bool) -> str:
    text = str(value)
    if redact:
        text = redact_text(text)
    if len(text) > limit:
        # Leave room for the ellipsis so the field never exceeds the bound.
        text = text[: max(0, limit - 1)] + "…"
    return text


class OperatorTools:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.log = get_logger("operator")

    async def run(self, tool: str, args: dict | None = None, *,
                  subject: str = "human:operator") -> dict:
        name = str(tool or "").strip()
        args = dict(args) if isinstance(args, dict) else {}
        canonical = ALIASES.get(name, name)
        if canonical == "approval.decide":
            decision = _decision(args)
            if not decision:
                decision = "deny" if name in ("approval.deny", "approval.reject") else "allow"
            args["decision"] = decision
            args["request_id"] = _request_id(args)
        spec = OPERATOR_TOOLS.get(canonical)
        if spec is None:
            supported = sorted(OPERATOR_TOOLS) + sorted(ALIASES)
            self._audit(name, None, args, ok=False, subject=subject,
                        error=f"unknown tool: {name}")
            return {
                "ok": False,
                "code": "UNKNOWN_TOOL",
                "error": f"没有这个操作工具：{name}",
                "supported": supported,
            }
        handler = getattr(self, "_" + canonical.replace(".", "_"), None)
        if handler is None:  # pragma: no cover - catalogue/handler mismatch
            return {"ok": False, "error": f"没有操作实现：{canonical}"}
        try:
            data = await handler(args)
        except SfoError as exc:
            self._audit(canonical, spec, args, ok=False, subject=subject,
                        error=f"{exc.code}: {exc.message}")
            return {"ok": False, "code": exc.code,
                    "error": f"{exc.code}: {exc.message}",
                    "detail": exc.detail}
        except Exception as exc:  # noqa: BLE001 - the chat must not die
            self.log.exception("operator tool %s failed", canonical)
            self._audit(canonical, spec, args, ok=False, subject=subject,
                        error=f"{type(exc).__name__}: {exc}")
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(data, dict):
            data = {"value": data}
        self._audit(canonical, spec, args, ok=True, subject=subject, data=data)
        return {"ok": True, "tool": canonical, "data": data}

    # -- audit -----------------------------------------------------------
    def _audit(self, requested: str, spec: OperatorTool | None, args: dict, *,
               ok: bool, subject: str, data: dict | None = None,
               error: str | None = None) -> None:
        """Append an immutable, redacted ``operator.action`` audit record.

        Both ``result`` and ``error`` used to be raw slices: a tool that
        echoed a bearer token (or an exception message containing a URL with
        userinfo) leaked it into the event log.  They now go through the
        shared redactor and are truncated to ``security.audit_max_field_chars``.
        The event log record itself is append-only; redaction happens before
        the append and never rewrites history.
        """
        try:
            security = getattr(getattr(self.app, "config", None),
                               "security", None)
            limit = _audit_limit(security)
            payload = {
                "tool": requested,
                "capability": spec.capability if spec else None,
                "subject": subject,
                "args": _redact_args(args),
                "ok": bool(ok),
            }
            if error:
                payload["error"] = _audit_text(error, limit,
                                               _audit_redact_enabled(security))
            if data:
                summary = json.dumps(_redact_data(data), ensure_ascii=False,
                                     default=str)
                payload["result"] = _audit_text(summary, limit,
                                                _audit_redact_enabled(security))
            project_id = args.get("project_id")
            self.app.eventlog.append("operator.action", payload,
                                     source="agent-assistant",
                                     project_id=str(project_id) if project_id else None)
        except Exception:
            self.log.debug("operator audit failed", exc_info=True)

    # -- handlers --------------------------------------------------------
    async def _sys_status(self, args: dict) -> dict:
        app = self.app
        projects = [{"id": p.id, "name": p.name, "status": p.status,
                     "progress": app.project_card(p.id).get("progress", 0)}
                    for p in app.projects.list()]
        return {
            "summary": app.state_summary(),
            "stats": app.stats(),
            "projects": projects,
            "pending_approvals": [r.to_dict() for r in
                                  app.approvals.list(status="pending", limit=50)],
            "agents": [a.to_dict() for a in app.supervisor.list()],
        }

    async def _project_list(self, args: dict) -> dict:
        return {"projects": [self.app.project_card(p.id)
                             for p in self.app.projects.list()]}

    async def _project_get(self, args: dict) -> dict:
        return self.app.project_card(str(args.get("project_id") or ""))

    async def _project_create(self, args: dict) -> dict:
        name = str(args.get("name") or "").strip()
        goal = str(args.get("goal") or "").strip()
        if not name:
            raise BadRequest("project name required")
        return await self.app.create_project(name, goal or name,
                                             created_by="agent-assistant")

    async def _project_attach(self, args: dict) -> dict:
        path = str(args.get("path") or "").strip()
        name = str(args.get("name") or "").strip()
        confirm = str(args.get("confirm") or "").strip()
        # Attaching widens the system's reach to an arbitrary host directory;
        # the human must echo the path (or the project name) in the same call.
        if not confirm or confirm not in (path, name):
            raise BadRequest(
                "project.attach requires confirm=<path>",
                detail={"path": path or None, "name": name or None})
        return await self.app.attach_project(
            name, path,
            goal=str(args.get("goal") or ""),
            allow_writes=bool(args.get("allow_writes", False)),
            created_by="agent-assistant")

    async def _project_update(self, args: dict) -> dict:
        project_id = str(args.get("project_id") or "")
        patch = args.get("patch")
        if not isinstance(patch, dict):
            raise BadRequest("project.update requires patch object")
        project = self.app.projects.update(project_id, patch)
        return self.app.project_card(project.id)

    async def _project_access(self, args: dict) -> dict:
        allow = bool(args.get("allow_writes", False))
        if allow and args.get("confirm") is not True:
            # Read-only is safe; enabling writes on an attached host directory
            # needs a second, explicit confirmation in the same call.
            raise BadRequest(
                "project.access requires confirm=true to enable writes",
                detail={"project_id": str(args.get("project_id") or "")})
        return await self.app.set_project_access(
            str(args.get("project_id") or ""), allow_writes=allow,
            by="agent-assistant")

    async def _project_archive(self, args: dict) -> dict:
        return await self.app.archive_project(
            str(args.get("project_id") or ""), by="agent-assistant")

    async def _project_delete(self, args: dict) -> dict:
        project_id = str(args.get("project_id") or "")
        target = self.app.projects.get(project_id)
        confirm = str(args.get("confirm") or "").strip()
        # The human must type the project name; never fill it from the record.
        if confirm not in (target.name, target.id):
            raise BadRequest(
                "project deletion requires confirm=<project name>",
                detail={"project_id": project_id, "name": target.name})
        purge = args.get("purge_workspace", True)
        if not isinstance(purge, bool):
            purge = True
        return await self.app.delete_project(
            project_id, purge_workspace=purge, confirm=confirm,
            by="agent-assistant")

    async def _project_complete(self, args: dict) -> dict:
        return await self.app.complete_project(str(args.get("project_id") or ""))

    async def _shell_exec(self, args: dict) -> dict:
        """The operator's own shell, bounded and audited.

        Operator intent typed into the chat is the same authority as the
        operator's terminal (§6.4), so this does not park in the approval queue
        — but it is not an unguarded pipe either: timeout + process-group kill,
        capped capture, secret-stripped environment, and the optional OS sandbox
        (``security.sandbox``) when the operator enabled one.
        """
        from pathlib import Path

        from ..agents.sandbox import wrap_shell_command
        from .shell import MAX_TIMEOUT_S, clamp_timeout, run_shell

        security = getattr(self.app.config, "security", None)
        if security is not None and not bool(getattr(security, "allow_shell", True)):
            self._log_shell({
                "tool": "shell.exec",
                "command": str(args.get("command") or ""),
                "approval": "denied",
                "error": "security.allow_shell=false",
            })
            raise BadRequest(
                "shell execution is disabled (security.allow_shell=false)")
        command = str(args.get("command") or "").strip()
        if not command:
            self._log_shell({
                "tool": "shell.exec", "approval": "denied",
                "error": "command is required",
            })
            raise BadRequest("command is required")
        operator_cfg = getattr(self.app.config, "operator", None)
        configured_max = float(getattr(security, "shell_max_timeout_s", MAX_TIMEOUT_S)
                              or MAX_TIMEOUT_S)
        default_timeout = float(getattr(
            operator_cfg, "shell_timeout_s", configured_max) or configured_max)
        timeout_s = clamp_timeout(args.get("timeout_s"),
                                  maximum=min(configured_max, MAX_TIMEOUT_S))
        if args.get("timeout_s") in (None, ""):
            timeout_s = min(default_timeout, configured_max, MAX_TIMEOUT_S)
        paths = getattr(self.app.config, "paths", None)
        default_root = Path(getattr(paths, "root", Path.cwd())).resolve()
        cwd = (Path(str(args.get("cwd") or default_root)).expanduser()).resolve()
        if cwd != default_root and default_root not in cwd.parents:
            self._log_shell({
                "tool": "shell.exec", "cwd": str(cwd), "command": command,
                "approval": "denied", "error": "cwd outside operator workspace",
            })
            raise BadRequest(
                f"cwd must stay inside the operator workspace: {default_root}")
        if not cwd.is_dir():
            self._log_shell({
                "tool": "shell.exec", "cwd": str(cwd), "command": command,
                "approval": "denied", "error": "cwd is not a directory",
            })
            raise BadRequest(f"cwd is not a directory: {cwd}")
        self._validate_shell_command(command, operator_cfg, cwd)
        writable = [default_root]
        state_dir = getattr(paths, "state_dir", None)
        if state_dir:
            writable.append(Path(state_dir))
        sandbox = wrap_shell_command(self.app.config, command, cwd=cwd,
                                     writable_paths=writable, logger=self.log)
        capture = int(getattr(operator_cfg, "shell_max_output_bytes",
                              64 * 1024) or 64 * 1024)
        result = await run_shell(
            command, cwd=cwd, timeout_s=timeout_s, sandbox=sandbox,
            max_capture=capture)
        result["log"] = self._log_shell({
            "tool": "shell.exec",
            "cwd": str(cwd),
            "command": command,
            "exit_code": result.get("exit_code"),
            "timed_out": bool(result.get("timed_out")),
            "duration_ms": result.get("duration_ms"),
            "stdout_bytes": len(str(result.get("stdout") or "").encode("utf-8")),
            "stderr_bytes": len(str(result.get("stderr") or "").encode("utf-8")),
            "truncated": bool(result.get("truncated")),
            "approval": "auto",
            "stdout_tail": str(result.get("stdout") or "")[-2000:],
            "stderr_tail": str(result.get("stderr") or "")[-1000:],
        })
        return result

    def _validate_shell_command(self, command: str, cfg: Any,
                               cwd: Any = None) -> None:
        """Fail closed unless the command is one whitelisted simple command."""
        allowed = {
            str(item).strip() for item in (
                getattr(cfg, "shell_commands", None) or [])
            if str(item).strip()
        }
        try:
            lexer = shlex.shlex(command, posix=True,
                                punctuation_chars=";&|<>`")
            lexer.whitespace_split = True
            tokens = list(lexer)
        except ValueError as exc:
            self._log_shell({
                "tool": "shell.exec", "command": command,
                "approval": "denied", "error": f"invalid command: {exc}",
            })
            raise BadRequest(f"invalid shell command: {exc}") from exc
        control = [token for token in tokens
                   if token and set(token) <= set(";&|<>`")]
        if control or "$(" in command:
            self._log_shell({
                "tool": "shell.exec", "command": command,
                "approval": "denied",
                "error": "shell control operators are not allowed",
            })
            raise BadRequest(
                "shell control operators are not allowed; run one simple "
                "whitelisted command per call")
        if not tokens:
            raise BadRequest("command is required")
        executable = re.split(r"[\\/]", tokens[0])[-1]
        if executable not in allowed:
            self._log_shell({
                "tool": "shell.exec", "command": command,
                "approval": "denied",
                "error": f"command {executable!r} is not allowed",
            })
            raise BadRequest(
                f"command {executable!r} is not in operator.shell_commands "
                f"({', '.join(sorted(allowed))})")
        dangerous = re.compile(
            r"(?is)(?<![A-Za-z0-9_])"
            r"(sudo|su|curl|wget|ssh|scp|dd|mkfs)"
            r"(?![A-Za-z0-9_])|"
            r"git\s+(push|reset\s+--hard|clean\s+-[a-z]*f)|"
            r"chmod\s+777")
        from ..security.capabilities import DANGEROUS_PATTERNS
        if any(pattern.search(command) for pattern in DANGEROUS_PATTERNS):
            self._log_shell({
                "tool": "shell.exec", "command": command,
                "approval": "denied",
                "error": "command matches a hard-denied system command",
            })
            raise BadRequest(
                "command matches a hard-denied system command")
        if executable == "rm" and cwd is not None:
            self._validate_del_targets(tokens[1:], cwd)
        if dangerous.search(command):
            self._log_shell({
                "tool": "shell.exec", "command": command,
                "approval": "denied", "error": "dangerous command pattern",
            })
            raise BadRequest("command matches a hard-denied operator pattern")

    def _validate_del_targets(self, targets: list, cwd: Any) -> None:
        from pathlib import Path

        from ..security.capabilities import is_within
        paths = getattr(self.app.config, "paths", None)
        roots = []
        for value in (getattr(paths, "root", None),
                      getattr(paths, "state_dir", None)):
            if not value:
                continue
            try:
                roots.append(Path(str(value)).expanduser().resolve())
            except (OSError, RuntimeError, ValueError):
                continue
        if not roots:
            return
        for token in targets:
            text = str(token or "")
            if not text or text.startswith("-"):
                continue
            literal = text.split("*")[0].split("?")[0].split("[")[0]
            if not literal:
                continue
            candidate = Path(literal).expanduser()
            if not candidate.is_absolute():
                candidate = Path(str(cwd)) / candidate
            try:
                target = candidate.resolve()
            except (OSError, RuntimeError, ValueError):
                self._log_shell({
                    "tool": "shell.exec", "command": text,
                    "approval": "denied", "error": "target is unresolvable",
                })
                raise BadRequest(
                    "target could not be resolved: " + text) from None
            if any(target == root for root in roots):
                self._log_shell({
                    "tool": "shell.exec", "command": text,
                    "approval": "denied", "error": "target is workspace root",
                })
                raise BadRequest(
                    "may not remove the operator workspace root: "
                    + str(target))
            if not any(is_within(target, root) for root in roots):
                self._log_shell({
                    "tool": "shell.exec", "command": text,
                    "approval": "denied", "error": "target outside workspace",
                })
                raise BadRequest(
                    "targets must stay inside the operator workspace: "
                    + str(target))

    def _log_shell(self, payload: dict) -> str:
        """Append one redacted JSON line and return its durable path."""
        from pathlib import Path

        paths = getattr(self.app.config, "paths", None)
        root = Path(getattr(paths, "root", Path.cwd())).resolve()
        directory = root / "logs" / "operator"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{time.strftime('%Y-%m-%d')}.log"
        record = {
            "ts": int(time.time() * 1000),
            "agent_id": "operator",
            **payload,
        }
        line = json.dumps(_redact_data(record), ensure_ascii=False,
                          default=str)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return str(target)

    async def _project_files(self, args: dict) -> dict:
        from pathlib import Path

        project = self.app.projects.get(str(args.get("project_id") or ""))
        root = Path(project.workspace).resolve()
        relative = str(args.get("path") or ".").strip() or "."
        target = (root / relative).resolve()
        if target != root and root not in target.parents:
            raise BadRequest("path escapes project workspace")
        if not target.exists():
            raise BadRequest(f"path does not exist: {relative}")
        entries = []
        for item in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name)):
            try:
                stat = item.stat()
            except OSError:
                continue
            if self._denied_path(item.resolve()):
                continue
            entries.append({
                "name": item.name,
                "type": "file" if item.is_file() else "dir",
                "size": stat.st_size if item.is_file() else None,
            })
        return {"path": relative, "entries": entries[:500]}

    def _denied_path(self, target) -> bool:
        from pathlib import Path

        state = Path(self.app.paths.state_dir).resolve()
        target = Path(target).resolve()
        if target == state:
            return True
        if state in target.parents:
            # Managed workspaces live under <state>/projects and must stay
            # readable; everything else inside the state dir is private.
            projects = (state / "projects").resolve()
            return not (target == projects or projects in target.parents)
        for name in ("config.json", "events", "logs", "run", "tmp", "state"):
            denied = (state / name).resolve()
            if target == denied or denied in target.parents:
                return True
        return False

    async def _project_read(self, args: dict) -> dict:
        import os
        from pathlib import Path

        project = self.app.projects.get(str(args.get("project_id") or ""))
        root = Path(project.workspace).resolve()
        relative = str(args.get("path") or "").strip()
        if not relative:
            raise BadRequest("path required")
        target = (root / relative).resolve()
        if target != root and root not in target.parents:
            raise BadRequest("path escapes project workspace")
        if not target.is_file():
            raise BadRequest(f"not a file: {relative}")
        if self._denied_path(target):
            raise BadRequest("path is not readable (StackFlowOS state)")
        offset = self._byte_arg(args.get("offset"), "offset", 0, 0,
                                2_000_000_000)
        requested_limit = args.get("limit")
        if requested_limit in (None, ""):
            requested_limit = args.get("max_bytes")
        limit = self._byte_arg(requested_limit, "limit", 16_384, 1, 65_536)
        with target.open("rb") as handle:
            total_bytes = int(os.fstat(handle.fileno()).st_size)
            if offset >= total_bytes:
                return {
                    "path": relative,
                    "content": "",
                    "offset": offset,
                    "total_bytes": total_bytes,
                    "next_offset": None,
                    "truncated": False,
                }
            handle.seek(offset)
            first = handle.read(1)
            while first and 0x80 <= first[0] <= 0xBF:
                offset += 1
                first = handle.read(1)
            if not first:
                return {
                    "path": relative,
                    "content": "",
                    "offset": offset,
                    "total_bytes": total_bytes,
                    "next_offset": None,
                    "truncated": False,
                }
            raw = first + handle.read(limit - 1)
        next_offset = offset + len(raw)
        if next_offset >= total_bytes:
            next_offset = None
        return {
            "path": relative,
            "content": raw.decode("utf-8", "replace"),
            "offset": offset,
            "total_bytes": total_bytes,
            "next_offset": next_offset,
            "truncated": next_offset is not None,
        }

    @staticmethod
    def _byte_arg(value: Any, name: str, default: int,
                  minimum: int, maximum: int) -> int:
        if value in (None, ""):
            return default
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise BadRequest(f"{name} must be an integer")
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            raise BadRequest(f"{name} must be an integer") from None
        if parsed < minimum or parsed > maximum:
            raise BadRequest(
                f"{name} must be between {minimum} and {maximum}")
        return parsed

    async def _task_list(self, args: dict) -> dict:
        tasks = self.app.projects.task_list(
            project_id=args.get("project_id") or None,
            status=args.get("status") or None)
        return {"tasks": [t.to_dict() for t in tasks]}

    async def _task_create(self, args: dict) -> dict:
        task = self.app.projects.add_task(
            str(args.get("project_id") or ""),
            str(args.get("title") or ""),
            str(args.get("description") or ""),
            role=args.get("role"),
            priority=_priority_arg(args.get("priority")),
            created_by="agent-assistant",
        )
        return task.to_dict()

    async def _task_update(self, args: dict) -> dict:
        patch = args.get("patch")
        if not isinstance(patch, dict):
            raise BadRequest("task.update requires patch object")
        patch = dict(patch)
        if "priority" in patch:
            patch["priority"] = _priority_arg(patch.get("priority"))
        return self.app.projects.task_update(
            str(args.get("task_id") or ""), patch).to_dict()

    async def _task_note(self, args: dict) -> dict:
        return self.app.projects.task_add_note(
            str(args.get("task_id") or ""),
            str(args.get("text") or ""),
            author="agent-assistant").to_dict()

    async def _task_check(self, args: dict) -> dict:
        task = self.app.projects.task_check(
            str(args.get("task_id") or ""),
            item_id=args.get("item_id"),
            text=args.get("text"),
            done=bool(args.get("done", True)),
            note=str(args.get("note") or ""))
        return task.to_dict()

    async def _agent_list(self, args: dict) -> dict:
        return {"agents": [a.to_dict() for a in self.app.supervisor.list(
            project_id=args.get("project_id") or None,
            status=args.get("status") or None)]}

    async def _agent_spawn(self, args: dict) -> dict:
        return await self.app.spawn_agent(
            str(args.get("role") or ""), args.get("project_id") or None,
            args.get("task_id") or None)

    async def _agent_kill(self, args: dict) -> dict:
        return {"ok": await self.app.kill_agent(str(args.get("agent_id") or ""))}

    async def _unit_list(self, args: dict) -> dict:
        """Operator view: every unit, not just spawned worker processes.

        ``registry.list()`` only holds workers, so ``sys.0``/``pi.0``/``mcp.0``
        were invisible here: the assistant could count 8 service units and still
        answer "没有 pi agent". Operators are allowed the whole ``ps`` view;
        workers keep the project-scoped ``unit.list`` sys action.
        """
        kind = str(args.get("kind") or "")
        tier = str(args.get("tier") or "")
        # ``service`` is a tier, not a kind: a model that passes it to ``kind``
        # used to get an empty list and conclude the units were gone.  Treat a
        # tier word in either slot as a tier filter.
        tiers = ("system", "service", "worker")
        if kind in tiers:
            kind, tier = "", tier or kind
        filters = {"kind": kind, "tier": tier,
                   "project_id": args.get("project_id")}
        filters = {key: value for key, value in filters.items() if value}
        project_id = args.get("project_id")
        # The control plane keeps the effective state (manual disable/drain
        # overlays included); without it a disabled ``pi.0`` would still read
        # ``ready`` and the assistant would tell the operator it is fine.
        control = getattr(self.app, "unit_control", None)
        state_of = getattr(control, "state_of", None)
        units = []
        for card in self.app.unit_cards():
            if kind and str(card.get("kind") or "") != kind:
                continue
            if tier and str(card.get("tier") or "worker") != tier:
                continue
            if project_id is not None and \
                    str(card.get("project_id") or "") != str(project_id):
                continue
            unit = dict(card)
            unit_id = str(unit.get("unit_id") or unit.get("work_id") or "")
            if unit_id and callable(state_of):
                try:
                    state = state_of(unit_id)
                except Exception:  # noqa: BLE001 - advisory overlay
                    state = None
                if state:
                    unit["state"] = state
            units.append(unit)
        return {"units": units, "filters": filters}

    async def _unit_kill(self, args: dict) -> dict:
        return await self.app.kill_unit(str(args.get("work_id") or ""))

    async def _approval_list(self, args: dict) -> dict:
        items = self.app.approvals.list(
            status=args.get("status") or None,
            project_id=args.get("project_id") or None, limit=200)
        # Lists carry the truncated preview only; the full text is available
        # from the approval detail view.
        return {"approvals": [a.to_public_dict() for a in items]}

    async def _approval_decide(self, args: dict) -> dict:
        request_id = _request_id(args)
        decision = _decision(args)
        if not request_id:
            raise BadRequest("approval.decide requires request_id")
        if not decision:
            raise BadRequest("approval.decide requires decision=allow|deny")
        confirm = str(args.get("confirm") or "").strip()
        if not _approval_confirm_ok(confirm, request_id, decision):
            raise BadRequest(
                "approval.decide requires confirm=<request_id>",
                detail={"request_id": request_id})
        mode = str(args.get("mode") or "once")
        if mode not in ("once", "session", "always"):
            mode = "once"
        request = await self.app.decide_approval(
            request_id, decision=decision, mode=mode,
            note=str(args.get("note") or "decided by assistant"),
            by="agent-assistant")
        return request

    async def _rule_list(self, args: dict) -> dict:
        return {"rules": [r.to_dict()
                          for r in self.app.policy.list_rules(active_only=False)]}

    async def _rule_create(self, args: dict) -> dict:
        rule = self.app.policy.add_rule(
            effect=str(args.get("effect") or "allow"),
            capability=str(args.get("capability") or ""),
            principal=str(args.get("principal") or "*"),
            scope=dict(args.get("scope") or {}),
            risk_max=str(args.get("risk_max") or "high"),
            expires_at=args.get("expires_at"),
            uses_left=args.get("uses_left"),
            note=str(args.get("note") or ""),
            created_by="agent-assistant",
        )
        return rule.to_dict()

    async def _rule_delete(self, args: dict) -> dict:
        return {"deleted": self.app.policy.delete_rule(
            str(args.get("rule_id") or args.get("id") or ""))}

    async def _config_get(self, args: dict) -> dict:
        return self.app.config.public_dict()

    async def _config_set(self, args: dict) -> dict:
        patch = args.get("patch")
        if not isinstance(patch, dict):
            patch = {k: v for k, v in args.items() if k != "tool"}
        if not patch:
            raise BadRequest("config.set requires a patch object")
        return await self.app.update_config(patch)

    async def _lease_list(self, args: dict) -> dict:
        return {"leases": [l.to_dict()
                           for l in self.app.leases.list(active_only=True)]}

    async def _lease_release(self, args: dict) -> dict:
        lease = self.app.leases.release(
            str(args.get("lease_id") or ""),
            holder=args.get("holder") or None,
            reason="operator_requested")
        return lease.to_dict()

    async def _memory_get(self, args: dict) -> dict:
        return {"value": self.app.memory.get(
            str(args.get("project_id") or ""), str(args.get("key") or ""))}

    async def _memory_set(self, args: dict) -> dict:
        project_id = str(args.get("project_id") or "")
        key = str(args.get("key") or "")
        value = self.app.memory.set(project_id, key, args.get("value"))
        self.app.eventlog.append("memory.updated", {
            "project_id": project_id, "key": key,
        }, source="agent-assistant", project_id=project_id)
        return {"project_id": project_id, "key": key, "value": value}

    async def _rule_update(self, args: dict) -> dict:
        patch = args.get("patch")
        if not isinstance(patch, dict):
            raise BadRequest("rule.update requires patch object")
        return self.app.policy.update_rule(
            str(args.get("rule_id") or args.get("id") or ""), patch).to_dict()

    async def _event_query(self, args: dict) -> dict:
        """Query the event stream with the same cursor contract as the agent tool.

        With no cursor (``since`` omitted/<=0) and no explicit filter, return
        the *newest* N records instead of the oldest N (``since(0)`` used to
        hide recent history); ``since>0`` keeps incremental semantics and any
        explicit filter (types/source/agent/time bound) selects the newest
        matching records.  Zero/negative timestamps mean "no bound" because
        models routinely fill optional integers with 0.
        """
        try:
            since = int(args.get("since") or 0)
            limit = int(args.get("limit") or 100)
        except (TypeError, ValueError):
            raise BadRequest("since and limit must be integers") from None
        project_id = args.get("project_id") or None

        def _positive_ts(value: Any) -> int | None:
            if value in (None, ""):
                return None
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise BadRequest("since_ts/until_ts must be integers") from None
            return number if number > 0 else None

        since_ts = _positive_ts(args.get("since_ts"))
        until_ts = _positive_ts(args.get("until_ts"))
        raw_types = args.get("types")
        if isinstance(raw_types, str):
            types = [item.strip() for item in raw_types.split(",")
                     if item.strip()]
        elif isinstance(raw_types, list):
            types = [str(item).strip() for item in raw_types
                     if str(item).strip()]
        else:
            types = None
        source = str(args.get("source") or "").strip() or None
        agent_id = str(args.get("agent_id") or "").strip() or None

        if types or source or agent_id or since_ts is not None \
                or until_ts is not None:
            records = self.app.eventlog.query(
                project_id=project_id, types=types, source=source,
                agent_id=agent_id, since_ts=since_ts, until_ts=until_ts,
                limit=limit)
        elif since > 0:
            records = self.app.eventlog.since(
                since, limit=limit, project_id=project_id)
        else:
            records = self.app.eventlog.query(
                project_id=project_id, limit=limit)
        return {"events": [r.to_dict() for r in records]}

    async def _llm_test(self, args: dict) -> dict:
        provider = getattr(self.app, "provider", None)
        if provider is None:
            raise BadRequest("no llm provider")
        result = await provider.ping()
        return {**result, "provider": getattr(provider, "name", ""),
                "model": getattr(provider, "model", "")}

    # -- autonomy --------------------------------------------------------
    def _autonomy_service(self):
        service = getattr(self.app, "autonomy", None)
        if service is None or getattr(service, "name", "") != "autonomy":
            raise BadRequest(
                "自治子系统未加载（autonomy extension unavailable）",
                detail={"fix": "确认 stackflowos.extensions 已注册 "
                               "stackflowos.autonomy"})
        return service

    async def _autonomy_status(self, args: dict) -> dict:
        return self._autonomy_service().status()

    async def _autonomy_patrol(self, args: dict) -> dict:
        dry_run = bool(args.get("dry_run", False))
        return await self._autonomy_service().run_patrol(
            trigger="operator", dry_run=dry_run)

    async def _autonomy_configure(self, args: dict) -> dict:
        patch = args.get("patch")
        if not isinstance(patch, dict) or not patch:
            raise BadRequest("autonomy.configure requires a patch object")
        confirm = str(args.get("confirm") or "").strip().lower()
        if confirm not in ("autonomy", "true", "yes", "1"):
            raise BadRequest(
                "autonomy.configure requires confirm=autonomy (or true)",
                detail={"fields": sorted(patch)})
        return await self._autonomy_service().configure(patch)


__all__ = ["OPERATOR_TOOLS", "ALIASES", "OperatorTools", "catalog_text"]
