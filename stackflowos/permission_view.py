"""Read-only permission visibility view for the operator UI.

The operator asked for one place that answers: *who can do what, what happens
automatically, what still needs a human, and what is blocked right now?*
This module projects **existing** data into one JSON-safe payload:

* the role table and each role's tools (``agents/roles.py`` + ``agents/tools.py``);
* the security defaults (``app.config.security`` / ``operator``, allowlisted
  fields only — no keys, tokens, passwords or TLS material);
* the capability catalogue and its default outcome (low auto-allow, medium /
  high ask-or-deny) computed the same way :class:`security.policy.PolicyEngine`
  defaults them, plus hard config blocks such as ``security.allow_shell=false``
  (reported as ``blocked`` because the worker executor refuses before policy);
* the active allow/deny rules (``app.policy.list_rules``) annotated for the
  requested project / agent (``scope`` values are redacted for display;
  policy matching still uses the raw rule);
* pending approvals and in-duty agent pending counts (``app.approvals``);
* one agent's recent capability denials / approval events (``app.eventlog``).

It intentionally never evaluates, consumes or mutates a policy decision.  The
only reads are ``list_rules``, ``approvals.list``, ``supervisor.list/get``,
``projects.get`` and ``eventlog.query``; the endpoint is safe for a viewer.

Contract: ``GET /api/permissions?project_id=&agent_id=`` returns
``{"ok": true, "data": {...}}`` with ``data.schema ==
"stackflow.permissions/v1"`` (documented in ``docs/team/repair-permissions.md``).
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Any

from .agents.roles import ROLES
from .agents.tools import TOOLS
from .errors import BadRequest, NotFound, ValidationError
from .protocol import now_ms as _now_ms
from .security.capabilities import (
    CAPABILITIES,
    RISK_ORDER,
    is_within,
    normalize_path,
    validate_project_id,
)
from .util.redact import redact_text

#: Payload schema version; bump when a field changes meaning.
SCHEMA = "stackflow.permissions/v1"

#: Pending approvals returned in each list (counts stay exact).
PENDING_LIMIT = 100

#: Recent capability/approval events returned for one agent.
AGENT_EVENT_LIMIT = 10

#: Tools the worker executor refuses when the workspace is read-only
#: (``agents/tools.py::ToolExecutor._prepare``), *before* policy is consulted.
READ_ONLY_BLOCKED_TOOLS: tuple[str, ...] = (
    "fs.write",
    "fs.delete",
    "shell.exec",
)

#: Role "actions" shown as a short permission summary in the UI.  Each maps to
#: the tools that implement it; the action outcome is the worst default outcome
#: among those tools ("none" when the role has none of them).
ACTION_TOOLS: dict[str, tuple[str, ...]] = {
    "read": ("fs.read", "fs.list"),
    "write": ("fs.write",),
    "delete": ("fs.delete",),
    "shell": ("shell.exec",),
    "net": ("net.fetch",),
    "spawn": ("agent.spawn",),
    "kill": ("agent.kill",),
    "project_update": ("project.update", "project.archive"),
    "memory_write": ("memory.set",),
    "capability": ("capability.call",),
}

#: Ordering for merging several tools' default outcomes into one action.
_OUTCOME_SEVERITY = {
    "none": 0, "allow": 1, "ask": 2, "deny": 3, "blocked": 4, "invalid": 5,
}

#: Event types summarised for an agent, mapped to a stable UI "kind".
_EVENT_KINDS: dict[str, str] = {
    "tool.denied": "denied",
    "capability.pending": "capability_pending",
    "capability.failed": "capability_failed",
    "approval.requested": "approval_requested",
    "approval.decided": "approval_decided",
    "approval.auto": "approval_auto",
    "approval.expired": "approval_expired",
    "approval.timeout": "approval_timeout",
}

#: Approval event types (the ``approval`` prefix is expanded by EventLog.query).
_APPROVAL_EVENT_TYPES: tuple[str, ...] = ("approval",)

_AGENT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def _safe_agent_id(value: str) -> str:
    """Validate an agent id query value (defensive; ids are not paths)."""
    if not _AGENT_ID_RE.fullmatch(value):
        raise BadRequest("invalid agent id", detail={"agent_id": value})
    return value


# -- small field helpers -----------------------------------------------------


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a dataclass/object or a plain dict."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _section(obj: Any, name: str) -> Any:
    return _field(obj, name, None)


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    return bool(value)


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clip(text: Any, limit: int) -> str:
    value = str(text if text is not None else "")
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def _redact(value: Any) -> Any:
    """Redact secrets inside free-form strings (approval scopes/reasons)."""
    if isinstance(value, dict):
        return {str(key): _redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value[:20]]
    if isinstance(value, str):
        return _clip(redact_text(value), 300)
    return value


def _now(value: int | None) -> int:
    if value is None:
        return int(_now_ms())
    return int(value)


# -- security defaults -------------------------------------------------------


def _security_view(app: Any) -> tuple[dict, dict]:
    """Return ``(security_block, defaults_block)`` from ``app.config``.

    Only an explicit allowlist of non-secret fields is copied: LLM keys, MCP
    headers/tokens, web user digests, TLS key paths and similar config never
    reach this payload.
    """
    config = _field(app, "config", None)
    sec = _section(config, "security")
    op = _section(config, "operator")
    auto_allow_low = _as_bool(_field(sec, "auto_allow_low", True), True)
    medium_default = str(_field(sec, "medium_default", "ask") or "ask")
    high_default = str(_field(sec, "high_default", "ask") or "ask")
    if medium_default not in ("ask", "deny"):
        medium_default = "ask"
    if high_default not in ("ask", "deny"):
        high_default = "ask"

    raw_commands = _field(op, "shell_commands", []) or []
    shell_commands: list[str] = []
    if isinstance(raw_commands, (list, tuple)):
        for item in raw_commands:
            text = str(item or "").strip()
            if text:
                shell_commands.append(text)

    security = {
        "auto_allow_low": auto_allow_low,
        "medium_default": medium_default,
        "high_default": high_default,
        "allow_shell": _as_bool(_field(sec, "allow_shell", True), True),
        # ``security.allow_shell=false`` disables shell.exec for workers
        # (agents/tools.py::ToolExecutor rejects it before approval) *and* the
        # operator/assistant shell (session/operator.py).  It is a hard
        # config block, not a policy default, so an allow rule cannot override
        # it; the view reports shell.exec as ``blocked`` in that case.
        "allow_shell_scope": "agents_and_operator",
        "allow_private_network": _as_bool(
            _field(sec, "allow_private_network", False), False),
        "sandbox": str(_field(sec, "sandbox", "off") or "off"),
        "sandbox_allow_network": _as_bool(
            _field(sec, "sandbox_allow_network", False), False),
        "approval_ttl_s": _as_int(_field(sec, "approval_ttl_s", 300), 300),
        "grant_ttl_s": _as_int(_field(sec, "grant_ttl_s", 3600), 3600),
        "shell_timeout_s": _as_int(_field(sec, "shell_timeout_s", 60), 60),
        "shell_max_timeout_s": _as_int(
            _field(sec, "shell_max_timeout_s", 600), 600),
        "workspace_git": _as_bool(_field(sec, "workspace_git", False), False),
        "operator": {
            "shell_commands": shell_commands,
            "max_tool_steps": _as_int(_field(op, "max_tool_steps", 12), 12),
            "repeat_call_limit": _as_int(
                _field(op, "repeat_call_limit", 1), 1),
            "shell_timeout_s": float(_field(op, "shell_timeout_s", 120.0) or 0),
            "shell_max_output_bytes": _as_int(
                _field(op, "shell_max_output_bytes", 65536), 65536),
            "max_tool_result_chars": _as_int(
                _field(op, "max_tool_result_chars", 65536), 65536),
        },
    }
    defaults = {
        "low": "allow" if auto_allow_low else "ask",
        "medium": "deny" if medium_default == "deny" else "ask",
        "high": "deny" if high_default == "deny" else "ask",
    }
    return security, defaults


def _default_outcome(risk: str, defaults: dict) -> str:
    """Default outcome for ``risk`` — mirrors ``PolicyEngine._default``."""
    order = RISK_ORDER.get(str(risk), RISK_ORDER["high"])
    if order <= RISK_ORDER["low"]:
        return defaults["low"]
    if order == RISK_ORDER["medium"]:
        return defaults["medium"]
    return defaults["high"]


# -- roles / tools / capabilities -------------------------------------------


def _tool_risk(spec: Any) -> tuple[str, str | None, bool]:
    """Return ``(effective_risk, capability_base_risk, registered)``."""
    capability = str(getattr(spec, "capability", "") or "")
    definition = CAPABILITIES.get(capability)
    base_risk = definition.risk if definition is not None else None
    hint = str(getattr(spec, "risk_hint", "low") or "low")
    if hint not in RISK_ORDER:
        hint = "low"
    effective = hint
    if base_risk is not None and RISK_ORDER.get(base_risk, 0) > RISK_ORDER.get(
            effective, 0):
        effective = base_risk
    return effective, base_risk, definition is not None


def _tool_view(spec: Any, defaults: dict, *, allow_shell: bool = True,
               roles: list[str] | None = None) -> dict:
    capability = str(getattr(spec, "capability", "") or "")
    risk, capability_risk, registered = _tool_risk(spec)
    name = str(getattr(spec, "name", "") or "")
    blocked_by_config = name == "shell.exec" and not allow_shell
    if blocked_by_config:
        outcome = "blocked"
    elif registered:
        outcome = _default_outcome(risk, defaults)
    else:
        outcome = "invalid"
    view = {
        "name": name,
        "capability": capability,
        "capability_risk": capability_risk,
        "risk_hint": str(getattr(spec, "risk_hint", "low") or "low"),
        "risk": risk,
        "description": str(getattr(spec, "description", "") or ""),
        "default_outcome": outcome,
        "auto_allow": outcome == "allow",
        "needs_approval": outcome == "ask",
        "denied_by_default": outcome == "deny",
        "blocked_by_config": blocked_by_config,
        "policy_supported": registered,
        "blocked_in_read_only": name in READ_ONLY_BLOCKED_TOOLS,
        # The role list only contains tools the role may use; the top-level
        # catalogue lists every tool with the roles that are allowed it.
        "roles": list(roles or []),
        "allowed": True,
    }
    return view


def _action_summary(tools: list[dict]) -> dict:
    by_name = {tool["name"]: tool for tool in tools}
    actions: dict[str, str] = {}
    for action, names in ACTION_TOOLS.items():
        outcomes = [by_name[name]["default_outcome"] for name in names
                    if name in by_name]
        if not outcomes:
            actions[action] = "none"
            continue
        actions[action] = max(
            outcomes, key=lambda item: _OUTCOME_SEVERITY.get(item, 4))
    return actions


def _role_summary(tools: list[dict]) -> dict:
    risk_counts = {"low": 0, "medium": 0, "high": 0}
    for tool in tools:
        risk = tool["risk"]
        risk_counts[risk] = risk_counts.get(risk, 0) + 1
    return {
        "tool_count": len(tools),
        "auto_allow": sum(1 for tool in tools if tool["auto_allow"]),
        "needs_approval": sum(1 for tool in tools if tool["needs_approval"]),
        "denied_by_default": sum(
            1 for tool in tools if tool["denied_by_default"]),
        "blocked_by_config": sum(
            1 for tool in tools if tool["blocked_by_config"]),
        "policy_supported": sum(
            1 for tool in tools if tool["policy_supported"]),
        "unsupported": sum(
            1 for tool in tools if not tool["policy_supported"]),
        "risk_counts": risk_counts,
        "actions": _action_summary(tools),
    }


def _role_views(defaults: dict, allow_shell: bool) -> list[dict]:
    roles: list[dict] = []
    for name, definition in ROLES.items():
        tools: list[dict] = []
        missing: list[str] = []
        for tool_name in definition.tools:
            spec = TOOLS.get(tool_name)
            if spec is None:
                missing.append(tool_name)
                continue
            tools.append(_tool_view(spec, defaults, allow_shell=allow_shell,
                                    roles=[name]))
        summary = _role_summary(tools)
        roles.append({
            "name": name,
            "display": definition.display,
            "description": definition.description,
            "color": definition.color,
            "ephemeral": bool(definition.ephemeral),
            "can_spawn": bool(definition.can_spawn),
            "default_task_role": bool(definition.default_task_role),
            "tools": tools,
            "missing_tools": missing,
            "summary": summary,
        })
    return roles


def _tool_catalogue(defaults: dict, allow_shell: bool) -> list[dict]:
    allowed: dict[str, list[str]] = {}
    for role_name, definition in ROLES.items():
        for tool_name in definition.tools:
            allowed.setdefault(tool_name, []).append(role_name)
    catalogue: list[dict] = []
    for tool_name in sorted(TOOLS):
        spec = TOOLS[tool_name]
        catalogue.append(_tool_view(
            spec, defaults, allow_shell=allow_shell,
            roles=allowed.get(tool_name, [])))
    return catalogue


def _unregistered_capabilities() -> list[dict]:
    """Capabilities referenced by tools but absent from the policy table.

    Purely diagnostic: the permission view must not hide a tool whose
    capability the policy layer would reject (today ``capability.call`` is the
    known case, tracked by the agent-runtime workstream).
    """
    found: dict[str, dict[str, set[str]]] = {}
    for role_name, definition in ROLES.items():
        for tool_name in definition.tools:
            spec = TOOLS.get(tool_name)
            if spec is None:
                continue
            capability = str(getattr(spec, "capability", "") or "")
            if not capability or capability in CAPABILITIES:
                continue
            entry = found.setdefault(capability, {"tools": set(), "roles": set()})
            entry["tools"].add(tool_name)
            entry["roles"].add(role_name)
    return [
        {"capability": capability,
         "tools": sorted(entry["tools"]),
         "roles": sorted(entry["roles"])}
        for capability, entry in sorted(found.items())
    ]


def _capability_matrix(defaults: dict, rules: list[dict],
                       allow_shell: bool = True) -> list[dict]:
    tool_map: dict[str, list[str]] = {}
    for tool_name, spec in TOOLS.items():
        capability = str(getattr(spec, "capability", "") or "")
        tool_map.setdefault(capability, []).append(tool_name)
    # A rule with ``capability="*"`` applies to every capability row; a rule
    # naming one capability only applies to that row.  Keeping the wildcard
    # counts separate lets each row add them once (no double counting).
    wildcard_counts = {"allow": 0, "deny": 0}
    rules_by_capability: dict[str, dict[str, int]] = {}
    for rule in rules:
        effect = rule.get("effect")
        if effect not in ("allow", "deny"):
            continue
        target = str(rule.get("capability") or "").strip()
        if target == "*":
            wildcard_counts[effect] += 1
            continue
        if not target:
            continue
        bucket = rules_by_capability.setdefault(
            target, {"allow": 0, "deny": 0})
        bucket[effect] += 1

    entries: list[dict] = []
    for name in sorted(CAPABILITIES,
                       key=lambda key: (-RISK_ORDER.get(
                           CAPABILITIES[key].risk, 2), key)):
        definition = CAPABILITIES[name]
        blocked_by_config = name == "shell.exec" and not allow_shell
        outcome = "blocked" if blocked_by_config else _default_outcome(
            definition.risk, defaults)
        tools = sorted(tool_map.get(name, []))
        own = rules_by_capability.get(name, {"allow": 0, "deny": 0})
        counts = {
            "allow": own["allow"] + wildcard_counts["allow"],
            "deny": own["deny"] + wildcard_counts["deny"],
        }
        entries.append({
            "name": name,
            "risk": definition.risk,
            "description": definition.description,
            "default_outcome": outcome,
            "auto_allow": outcome == "allow",
            "needs_approval": outcome == "ask",
            "denied_by_default": outcome == "deny",
            "blocked_by_config": blocked_by_config,
            "blocked_in_read_only": name in READ_ONLY_BLOCKED_TOOLS,
            "tools": tools,
            "allow_rules": counts["allow"],
            "deny_rules": counts["deny"],
        })
    return entries


# -- rules -------------------------------------------------------------------


def _rule_scope(rule: Any) -> dict:
    scope = _field(rule, "scope", {}) or {}
    return scope if isinstance(scope, dict) else {}


def _project_relevant(rule: Any, project: Any) -> bool:
    """Whether an active rule can apply inside ``project``.

    Rules with an explicit ``project_id`` match only that project.  Rules with
    a path constraint match when the path range overlaps the project workspace
    (or, for globs, when the fixed prefix could overlap it).  Everything else
    is a global rule (e.g. ``command_regex`` on shell or a ``domain`` rule) and
    is treated as relevant to every project.
    """
    scope = _rule_scope(rule)
    pid = scope.get("project_id")
    if pid is not None:
        return project is not None and str(pid) == str(_field(project, "id", ""))
    if project is None:
        return False
    workspace = _field(project, "workspace", "") or ""
    if not workspace:
        return True
    raw_paths = [scope.get(key) for key in ("path_prefix", "path")
                 if isinstance(scope.get(key), str) and scope.get(key)]
    if raw_paths:
        try:
            boundary = normalize_path(str(workspace))
        except (OSError, RuntimeError, ValueError):
            return True
        for raw in raw_paths:
            try:
                target = normalize_path(str(raw))
            except (OSError, RuntimeError, ValueError):
                continue
            if is_within(target, boundary) or is_within(boundary, target):
                return True
        return False
    glob = scope.get("path_glob")
    if isinstance(glob, str) and glob:
        # A glob's fixed prefix decides whether it can reach the workspace.
        prefix = re.split(r"[*?\[]", glob)[0]
        if not prefix:
            return True
        try:
            boundary_of = normalize_path(str(workspace))
            prefix_path = normalize_path(prefix)
        except (OSError, RuntimeError, ValueError):
            return True
        return is_within(prefix_path, boundary_of) or is_within(
            boundary_of, prefix_path)
    # No project/path constraint: global rule.
    return True


def _capability_relevant(rule: Any, role_tools: list[dict]) -> bool:
    capability = str(_field(rule, "capability", "") or "")
    if capability == "*" or not capability:
        return True
    return any(tool.get("capability") == capability for tool in role_tools)


def _agent_relevant(rule: Any, agent: Any, role_tools: list[dict]) -> bool:
    agent_id = str(_field(agent, "id", "") or "")
    principal = str(_field(rule, "principal", "*") or "*")
    try:
        matched = fnmatch.fnmatchcase(agent_id, principal)
    except Exception:  # noqa: BLE001 - a bad pattern must not break the view
        matched = False
    if not matched:
        return False
    return _capability_relevant(rule, role_tools)


def _annotate_rule(rule: Any, *, project: Any, agent: Any,
                   role_tools: list[dict]) -> dict:
    """``rule.to_dict()`` plus the relevance flags for the current filters.

    Relevance is computed from the raw rule (matching must keep seeing the
    real scope); the returned copy redacts ``scope`` with the same helper used
    for approvals, so a standing "always" rule materialised from a pending
    request that carried a credential (e.g. an ``Authorization`` header in a
    shell command) cannot leak it through ``/api/permissions``.
    """
    raw = _field(rule, "to_dict", None)
    if callable(raw):
        data = raw()
    elif isinstance(rule, dict):
        data = dict(rule)
    else:
        data = {}
    if not isinstance(data, dict):
        data = {}
    project_ok = _project_relevant(rule, project) if project is not None else True
    agent_ok = (_agent_relevant(rule, agent, role_tools)
                if agent is not None else True)
    scope = data.get("scope")
    if not isinstance(scope, dict):
        scope = _rule_scope(rule)
    data["scope"] = _redact(scope)
    data.update({
        "active": True,
        "applies_to_project": bool(project_ok) if project is not None else True,
        "applies_to_agent": bool(agent_ok) if agent is not None else True,
        "relevant": bool(project_ok and agent_ok),
    })
    return data


def _active_rules(app: Any) -> list[Any]:
    policy = _field(app, "policy", None)
    if policy is None:
        return []
    list_rules = getattr(policy, "list_rules", None)
    if not callable(list_rules):
        return []
    try:
        return list(list_rules(active_only=True))
    except Exception:  # noqa: BLE001 - a broken rule store must not break UI
        return []


def _rule_summary(rules: list[dict], *, active_total: int) -> dict:
    allow = sum(1 for rule in rules if rule.get("effect") == "allow")
    deny = sum(1 for rule in rules if rule.get("effect") == "deny")
    grants = sum(1 for rule in rules if rule.get("source") == "grant")
    return {
        "active": active_total,
        "relevant": len(rules),
        "allow": allow,
        "deny": deny,
        "grants": grants,
    }


# -- approvals / events ------------------------------------------------------


def _approval_project(request: Any) -> str | None:
    project_id = _field(request, "project_id", None)
    if project_id:
        return str(project_id)
    scope = _field(request, "scope", {}) or {}
    if isinstance(scope, dict) and scope.get("project_id"):
        return str(scope["project_id"])
    return None


def _approval_view(request: Any, now: int) -> dict:
    """Compact pending approval: enough to see what is stuck, no preview body.

    Full previews stay behind the authenticated approval detail endpoint; this
    summary never echoes file content or command bodies.  ``scope`` strings are
    redacted because a shell scope can carry a credential in its command.
    """
    created_at = _as_int(_field(request, "created_at", 0), 0)
    expires_at = _as_int(_field(request, "expires_at", 0), 0)
    return {
        "id": str(_field(request, "id", "") or ""),
        "principal": str(_field(request, "principal", "") or ""),
        "capability": str(_field(request, "capability", "") or ""),
        "risk": str(_field(request, "risk", "") or ""),
        "scope": _redact(_field(request, "scope", {}) or {}),
        "reason": _clip(redact_text(str(_field(request, "reason", "") or "")), 300),
        "project_id": _approval_project(request),
        "task_id": _field(request, "task_id", None),
        "status": str(_field(request, "status", "") or ""),
        "mode": _field(request, "mode", None),
        "created_at": created_at,
        "expires_at": expires_at,
        "age_ms": max(0, now - created_at) if created_at else None,
        "expires_in_ms": max(0, expires_at - now) if expires_at else None,
    }


def _all_pending(app: Any) -> list[Any]:
    broker = _field(app, "approvals", None)
    list_approvals = getattr(broker, "list", None)
    if not callable(list_approvals):
        return []
    try:
        return list(list_approvals(status="pending", limit=10000))
    except Exception:  # noqa: BLE001
        return []


def _event_summary(record: Any, now: int) -> dict:
    """One capability-denial / approval event, without previews or payloads."""
    data = _field(record, "data", {}) or {}
    if not isinstance(data, dict):
        data = {}
    request = data.get("request") if isinstance(data.get("request"), dict) else {}
    event_type = str(_field(record, "type", "") or "")
    reason = (data.get("reason") or data.get("policy_reason")
              or data.get("note") or data.get("message") or data.get("error"))
    capability = data.get("capability") or request.get("capability")
    request_id = (data.get("request_id") or data.get("approval_id")
                  or request.get("id"))
    decision = data.get("decision") or data.get("status")
    ts = _as_int(_field(record, "ts", 0), 0)
    return {
        "seq": _as_int(_field(record, "seq", 0), 0),
        "ts": ts,
        "type": event_type,
        "kind": _EVENT_KINDS.get(event_type, "other"),
        "tool": data.get("tool"),
        "capability": capability,
        "request_id": request_id,
        "principal": data.get("principal") or request.get("principal"),
        "risk": data.get("risk") or request.get("risk"),
        "decision": decision,
        "by": data.get("by") or data.get("decided_by"),
        "status": data.get("status") or request.get("status"),
        "reason": _clip(redact_text(str(reason)), 200) if reason else None,
        "project_id": _field(record, "project_id", None),
        "age_ms": max(0, now - ts) if ts else None,
    }


def _recent_events(app: Any, agent: Any, project_id: str | None,
                   now: int, limit: int = AGENT_EVENT_LIMIT) -> list[dict]:
    """Newest capability denials + approval events for one agent.

    ``tool.denied`` / capability events carry ``agent_id``; approval events
    carry ``principal`` (the agent id), so they are filtered after querying.
    The result is bounded and never includes previews or command bodies.
    """
    eventlog = _field(app, "eventlog", None)
    query = getattr(eventlog, "query", None)
    if not callable(query):
        return []
    agent_id = str(_field(agent, "id", "") or "")
    scan = max(limit * 4, 40)
    records: dict[int, Any] = {}
    try:
        for record in query(agent_id=agent_id, types=["tool.denied"],
                            limit=limit):
            records[record.seq] = record
    except Exception:  # noqa: BLE001 - telemetry read must degrade, not fail
        pass
    for types in (["capability.pending", "capability.failed"],
                  list(_APPROVAL_EVENT_TYPES)):
        try:
            found = query(project_id=project_id, types=types, limit=scan)
        except Exception:  # noqa: BLE001
            continue
        for record in found:
            data = _field(record, "data", {}) or {}
            if not isinstance(data, dict):
                continue
            principal = data.get("principal")
            request = data.get("request")
            if not principal and isinstance(request, dict):
                principal = request.get("principal")
            if str(principal or "") == agent_id:
                records[record.seq] = record
    ordered = [records[seq] for seq in sorted(records, reverse=True)][:limit]
    return [_event_summary(record, now) for record in ordered]


# -- project / agent views ---------------------------------------------------


def _workspace_state(project: Any) -> dict:
    workspace = str(_field(project, "workspace", "") or "")
    path = Path(workspace) if workspace else None
    exists = False
    writable_fs = False
    if path is not None:
        try:
            exists = path.is_dir()
            writable_fs = bool(exists and os.access(path, os.W_OK))
        except OSError:
            exists = False
            writable_fs = False
    return {"workspace": workspace, "exists": exists, "fs_writable": writable_fs}


def _project_view(app: Any, project: Any, *, project_rules: list[dict],
                  pending_project: list[Any], now: int) -> dict:
    workspace = _workspace_state(project)
    status = str(_field(project, "status", "") or "")
    mode = str(_field(project, "workspace_mode", "managed") or "managed")
    external = bool(_field(project, "external", False))
    if mode == "attached-ro":
        reason: str | None = "attached-ro"
    elif status == "archived":
        reason = "archived"
    else:
        reason = None
    writable = reason is None
    blocked = list(READ_ONLY_BLOCKED_TOOLS) if not writable else []

    pending_views = [_approval_view(item, now)
                     for item in pending_project[:PENDING_LIMIT]]
    project_id = str(_field(project, "id", "") or "")
    pending_by_agent: dict[str, int] = {}
    for item in pending_project:
        principal = str(_field(item, "principal", "") or "")
        if principal:
            pending_by_agent[principal] = pending_by_agent.get(principal, 0) + 1

    supervisor = _field(app, "supervisor", None)
    agents: list[dict] = []
    list_agents = getattr(supervisor, "list", None)
    if callable(list_agents):
        try:
            roster = list_agents(project_id=project_id)
        except Exception:  # noqa: BLE001
            roster = []
        for agent in roster:
            status_text = str(_field(agent, "status", "") or "")
            if status_text == "dead":
                continue
            agent_id = str(_field(agent, "id", "") or "")
            agents.append({
                "id": agent_id,
                "role": str(_field(agent, "role", "") or ""),
                "display_name": str(
                    _field(agent, "display_name", "") or agent_id),
                "status": status_text,
                "pending_approvals": pending_by_agent.get(agent_id, 0),
            })

    allow_rules = [rule for rule in project_rules
                   if rule.get("effect") == "allow"]
    deny_rules = [rule for rule in project_rules
                  if rule.get("effect") == "deny"]
    return {
        "id": project_id,
        "name": str(_field(project, "name", "") or project_id),
        "status": status,
        "workspace": workspace["workspace"],
        "workspace_mode": mode,
        "external": external,
        "attached": external,
        "writable": writable,
        "read_only": not writable,
        "read_only_reason": reason,
        "workspace_exists": workspace["exists"],
        "workspace_writable": workspace["fs_writable"],
        "blocked_tools": blocked,
        "rules": project_rules,
        "allow_rules": allow_rules,
        "deny_rules": deny_rules,
        "rule_counts": {"allow": len(allow_rules), "deny": len(deny_rules),
                        "total": len(project_rules)},
        "pending_approvals": pending_views,
        "pending_count": len(pending_project),
        "agents": agents,
    }


def _agent_view(app: Any, agent: Any, *, project: Any, project_view: dict | None,
                role_views: list[dict], agent_rules: list[dict],
                pending_agent: list[Any], now: int) -> dict:
    role_name = str(_field(agent, "role", "") or "")
    role_view = next((item for item in role_views
                      if item["name"] == role_name), None)
    tools = list(role_view["tools"]) if role_view is not None else []
    pending_views = [_approval_view(item, now)
                     for item in pending_agent[:PENDING_LIMIT]]
    return {
        "id": str(_field(agent, "id", "") or ""),
        "display_name": str(
            _field(agent, "display_name", "") or _field(agent, "id", "")),
        "role": role_name,
        "role_display": (role_view["display"] if role_view is not None
                         else role_name),
        "role_description": (role_view["description"]
                             if role_view is not None else ""),
        "status": str(_field(agent, "status", "") or ""),
        "project_id": _field(agent, "project_id", None),
        "task_id": _field(agent, "task_id", None),
        "principal": str(_field(agent, "id", "") or ""),
        "tools": tools,
        "tool_summary": (role_view["summary"] if role_view is not None else {}),
        "writable": (project_view["writable"] if project_view else None),
        "read_only": (project_view["read_only"] if project_view else None),
        "pending_approvals": pending_views,
        "pending_count": len(pending_agent),
        "matched_rules": agent_rules,
        "recent_events": _recent_events(
            app, agent, (project_view["id"] if project_view else None), now),
    }


# -- validation / composition ------------------------------------------------


def _normalise_filter(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise BadRequest(f"{name} must be a string")
    text = value.strip()
    return text or None


def _resolve_project(app: Any, project_id: str | None) -> Any:
    if project_id is None:
        return None
    try:
        validate_project_id(project_id)
    except ValidationError:
        raise
    store = _field(app, "projects", None)
    if store is None:
        raise NotFound(f"project {project_id!r} not found",
                       detail={"project_id": project_id})
    try:
        return store.get(project_id)
    except NotFound:
        raise NotFound(f"project {project_id!r} not found",
                       detail={"project_id": project_id}) from None


def _resolve_agent(app: Any, agent_id: str | None) -> Any:
    if agent_id is None:
        return None
    safe = _safe_agent_id(agent_id)
    supervisor = _field(app, "supervisor", None)
    get = getattr(supervisor, "get", None)
    if not callable(get):
        raise NotFound(f"agent not found: {safe}", detail={"agent_id": safe})
    try:
        return get(safe)
    except NotFound:
        raise NotFound(f"agent not found: {safe}",
                       detail={"agent_id": safe}) from None


def _project_block(app: Any, project_id: str | None) -> Any:
    if project_id is None:
        return None
    store = _field(app, "projects", None)
    get = getattr(store, "get", None)
    if not callable(get):
        return None
    try:
        return get(str(project_id))
    except Exception:  # noqa: BLE001 - stale agent project id is not fatal
        return None


def build_permission_view(app: Any, *, project_id: Any = None,
                          agent_id: Any = None,
                          now_ms: int | None = None) -> dict:
    """Build the ``stackflow.permissions/v1`` payload.

    Read-only: no rule/approval/agent mutation and no policy evaluation side
    effects.  Raises ``BadRequest`` / ``ValidationError`` for malformed ids and
    ``NotFound`` for unknown projects/agents (mapped by ``WebAPI``).
    """
    now = _now(now_ms)
    wanted_project = _normalise_filter(project_id, "project_id")
    wanted_agent = _normalise_filter(agent_id, "agent_id")

    project = _resolve_project(app, wanted_project)
    agent = _resolve_agent(app, wanted_agent)
    if agent is not None:
        agent_project_id = _field(agent, "project_id", None)
        if wanted_project is not None and agent_project_id not in (None,):
            if str(agent_project_id) != wanted_project:
                raise BadRequest(
                    "agent does not belong to project",
                    detail={"agent_id": _field(agent, "id", None),
                            "project_id": wanted_project,
                            "agent_project_id": str(agent_project_id)})
        if project is None and agent_project_id:
            project = _project_block(app, str(agent_project_id))
    if project is not None and wanted_project is None:
        wanted_project = str(_field(project, "id", "") or "") or None

    security, defaults = _security_view(app)
    allow_shell = bool(security.get("allow_shell", True))
    role_views = _role_views(defaults, allow_shell)
    # Agent relevance is judged against *that agent's* role tools, never the
    # union of every role's tools (an architect has no shell.exec, so a shell
    # rule can never concern it).
    agent_role_tools: list[dict] = []
    if agent is not None:
        agent_role = next(
            (item for item in role_views
             if item["name"] == str(_field(agent, "role", "") or "")), None)
        if agent_role is not None:
            agent_role_tools = list(agent_role["tools"])

    all_active_rules = _active_rules(app)
    annotated: list[dict] = []
    for rule in all_active_rules:
        annotated.append(_annotate_rule(
            rule, project=project, agent=agent, role_tools=agent_role_tools))

    has_project = project is not None
    has_agent = agent is not None
    if has_project or has_agent:
        relevant_rules = [rule for rule in annotated if rule["relevant"]]
    else:
        relevant_rules = annotated

    if has_project:
        project_rules = [rule for rule in annotated
                         if rule["applies_to_project"]]
    else:
        project_rules = []
    if has_agent:
        agent_rules = [rule for rule in annotated
                       if rule["applies_to_agent"]
                       and (rule["applies_to_project"] if has_project else True)]
    else:
        agent_rules = []

    pending_all = _all_pending(app)
    pending_project: list[Any] = []
    pending_agent: list[Any] = []
    if has_project:
        pending_project = [
            item for item in pending_all
            if _approval_project(item) == str(_field(project, "id", ""))]
    if has_agent:
        agent_identity = str(_field(agent, "id", ""))
        pending_agent = [
            item for item in pending_all
            if str(_field(item, "principal", "")) == agent_identity]
    if has_project and has_agent:
        pending_query = [item for item in pending_agent
                         if _approval_project(item)
                         == str(_field(project, "id", ""))]
    elif has_project:
        pending_query = pending_project
    elif has_agent:
        pending_query = pending_agent
    else:
        pending_query = pending_all
    pending_views = [_approval_view(item, now)
                     for item in pending_query[:PENDING_LIMIT]]

    project_view = (_project_view(app, project, project_rules=project_rules,
                                  pending_project=pending_project, now=now)
                    if has_project else None)
    agent_view = (_agent_view(app, agent, project=project,
                              project_view=project_view, role_views=role_views,
                              agent_rules=agent_rules,
                              pending_agent=pending_agent, now=now)
                  if has_agent else None)

    return {
        "schema": SCHEMA,
        "generated_at": now,
        "filters": {"project_id": wanted_project, "agent_id": wanted_agent},
        "defaults": defaults,
        "security": security,
        "roles": role_views,
        "tools": _tool_catalogue(defaults, allow_shell),
        "capabilities": _capability_matrix(defaults, relevant_rules,
                                           allow_shell=allow_shell),
        "unregistered_capabilities": _unregistered_capabilities(),
        "rules": relevant_rules,
        "rule_summary": _rule_summary(
            relevant_rules, active_total=len(all_active_rules)),
        "pending_approvals": pending_views,
        "pending_count": len(pending_query),
        "project": project_view,
        "agent": agent_view,
    }


__all__ = [
    "ACTION_TOOLS",
    "AGENT_EVENT_LIMIT",
    "PENDING_LIMIT",
    "READ_ONLY_BLOCKED_TOOLS",
    "SCHEMA",
    "build_permission_view",
]
