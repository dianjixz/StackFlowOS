# 权限清晰化交接（2026-12-17，task-4）

> 负责人：permissions。范围：`GET /api/permissions` 只读视图 + Agent 对话侧栏
> "权限"卡片 + 派工弹窗角色权限摘要 + 项目详情 "Agent 权限" 区块。
> 目标：不改任何权限判定逻辑，只让"谁能做什么、什么自动放行、什么要人批、
> 当前卡在哪"在 API/UI 中一目了然。
>
> 分支：`feat/chat-rolling-summary`（基线 `52f3f24`）。未做任何 git 写操作；
> 未运行全量 pytest；未覆盖 `stackflowos/webassets/**`（由 lead 统一构建）；
> 未改 `app.py`、`projects/store.py`、`agents/roles.py`、`agents/tools.py`、
> `ai/**`、`security/**`、`pi_agent/**`、`webui/src/screens/pi/**`、
> `webui/src/i18n/keys/pi.ts`、`webui/src/i18n/extra.ts`。

## 0. 改动文件

| 文件 | 状态 | 内容 |
|---|---|---|
| `stackflowos/permission_view.py` | 新增 | 纯只读投影：角色矩阵、安全默认值、能力默认结果、规则相关性、待审批、单 agent 事件摘要 |
| `stackflowos/web/api.py` | 修改 | 注册 `GET /api/permissions`（`permissions_view` handler），调用 `build_permission_view` |
| `webui/src/api/client.ts` | 修改 | `api.getPermissions({ projectId, agentId })`（纯 GET） |
| `webui/src/screens/agents/permissions.ts` | 新增 | `stackflow.permissions/v1` 前端类型、normaliser、action/outcome/mode 展示 helper |
| `webui/src/screens/agents/useAgentPermissions.ts` | 新增 | 独立、可静默降级的 `/api/permissions?agent_id=...` 加载 hook |
| `webui/src/screens/agents/PermissionsCard.tsx` | 新增 | 对话侧栏"权限"卡片 |
| `webui/src/screens/agents/ChatView.tsx` | 修改 | 侧栏挂载 `PermissionsCard`；刷新按钮同时刷新权限视图 |
| `webui/src/screens/agents/SpawnDialog.tsx` | 修改 | 选中角色后展示角色工具/动作摘要，随项目读写模式切换提示 |
| `webui/src/screens/projects/types.ts` | 修改 | `ProjectPermissions` / 规则 / 能力条目类型 |
| `webui/src/screens/projects/data.ts` | 修改 | `normalizeProjectPermissions`（拒绝畸形 payload） |
| `webui/src/screens/projects/ProjectDetail.tsx` | 修改 | 新增 "Agent 权限" 区块（工作区访问、默认值、规则摘要、需审批/受限能力、attached-ro 说明、跳转） |
| `webui/src/i18n/keys/agents.ts` | 修改 | 中英：`agents.perms.*`（42 键）+ `agents.spawn.perms.*`（9 键） |
| `webui/src/i18n/keys/projects.ts` | 修改 | 中英：`prj.perms.*`（41 键） |
| `tests/test_web_permissions.py` | 新增 | 15 个用例（真实 App + WebAPI 端到端 + strict config） |
| `tests/test_front_permissions.py` | 新增 | 15 个用例（文本级前端/i18n/降级/只读守卫） |
| `docs/team/repair-permissions.md` | 新增 | 本交接 |

未新建 keys 文件；未改 `pi.ts` / `extra.ts`；未改现有屏幕布局结构（仅在
ProjectDetail 内容区新增一个 section，在 ChatView 侧栏新增一张卡片、在
SpawnDialog 表单内新增一块摘要）。

## 1. 端点契约

### `GET /api/permissions?project_id=&agent_id=`

- **只读**：不调用 `policy.evaluate*` / `add_rule` / `decide` / `complete` 等
  任何写路径；只读 `policy.list_rules(active_only=True)`、`approvals.list`、
  `supervisor.get/list`、`projects.get`、`eventlog.query`。测试
  `test_endpoint_is_read_only` 断言调用前后 rules、pending approvals、agents、
  `eventlog.last_seq` 均不变。
- **鉴权**：登录即可读；viewer 可读（GET，不触发 `_operator_refusal`）。
  `test_bad_parameters_unknown_ids_and_viewer_access` 用 `AdmissionDecision`
  的 viewer/operator 各验证一次。
- **响应包络**：与其他 REST 一致：`{"ok": true, "data": {...}}`；
  `data.schema == "stackflow.permissions/v1"`。
- **参数**：
  - `project_id`：项目 id（`validate_project_id` 规则，`[A-Za-z0-9][A-Za-z0-9._-]{0,63}`）。
  - `agent_id`：Agent id（`[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`）。
  - 缺省/空串/纯空白 = 未传。只传 `agent_id` 时由 `agent.project_id` 推导项目
    上下文；两者都传时必须一致。

| 情况 | HTTP | error.code | 说明 |
|---|---|---|---|
| 无参数 / 仅空白 | 200 | — | 全局视图：`project=null, agent=null`，规则=全部 active |
| `project_id=../etc` 等坏格式 | 400 | `VALIDATION` | `validate_project_id` 拒绝路径/非法 id |
| `agent_id=../x` / 含空格 | 400 | `BAD_REQUEST` | 防御性校验，agent id 不参与路径拼接 |
| 未知 `project_id` | 404 | `NOT_FOUND` | 与 `/api/projects/{id}` 一致 |
| 未知 `agent_id` | 404 | `NOT_FOUND` | 与 supervisor 一致 |
| `project_id` 与 agent 所属项目不一致 | 400 | `BAD_REQUEST` | `detail` 带 `agent_project_id` / `project_id` |
| 意外异常 | 500 | `INTERNAL` | 由 `WebAPI.handle` 统一收敛，不泄露文本 |

### 响应字段（`data`）

| 字段 | 含义 |
|---|---|
| `schema` / `generated_at` / `filters` | 版本、生成毫秒时间戳、回显过滤参数 |
| `defaults` | `{low, medium, high}`：按 `security.auto_allow_low/medium_default/high_default` 计算的默认结果（`allow`/`ask`/`deny`），与 `PolicyEngine._default` 一致 |
| `security` | **白名单**字段：`auto_allow_low`、`medium_default`、`high_default`、`allow_shell`、`allow_shell_scope`（恒 `"agents_and_operator"`，说明它同时约束 worker `shell.exec` 与助手/operator shell，不涉及 pi CLI）、`allow_private_network`、`sandbox`、`sandbox_allow_network`、`approval_ttl_s`、`grant_ttl_s`、`shell_timeout_s`、`shell_max_timeout_s`、`workspace_git`、`operator.{shell_commands,max_tool_steps,repeat_call_limit,shell_timeout_s,shell_max_output_bytes,max_tool_result_chars}` |
| `roles[]` | 顺序同 `ROLES`：`name/display/description/color/ephemeral/can_spawn/default_task_role/tools[]/missing_tools[]/summary` |
| `roles[].tools[]` | `name`、`capability`、`capability_risk`、`risk_hint`、`risk`（两者取大）、`description`、`default_outcome`（`allow|ask|deny|blocked|invalid`）、`auto_allow`、`needs_approval`、`denied_by_default`、`blocked_by_config`、`policy_supported`、`blocked_in_read_only`、`allowed`（角色列表内恒 true）、`roles` |
| `roles[].summary` | `tool_count`、`auto_allow`、`needs_approval`、`denied_by_default`、`blocked_by_config`、`policy_supported`、`unsupported`、`risk_counts`、`actions`（`read/write/delete/shell/net/spawn/kill/project_update/memory_write/capability` → `allow|ask|deny|blocked|invalid|none`，取该动作对应工具的最严结果） |
| `tools[]` | 全量工具目录（`TOOLS` 全部）：字段同上 + `roles`（允许该工具的 role 名列表）；`project.delete` 的 `roles=[]` |
| `capabilities[]` | 按风险降序（high→medium→low）：`name/risk/description/default_outcome/auto_allow/needs_approval/denied_by_default/blocked_by_config/blocked_in_read_only/tools/allow_rules/deny_rules`；`allow_rules/deny_rules` 统计当前查询范围内 `relevant` 规则（含通配 `*`） |
| `unregistered_capabilities[]` | 被角色工具引用、但不在 `security.capabilities.CAPABILITIES` 的能力（`capability/tools/roles`）。正常情况下为 `[]`；若策略层缺少能力，该工具在 `roles[].tools` 中标记 `policy_supported=false` / `default_outcome="invalid"`，而不是被隐藏 |
| `rules[]` | 当前查询范围 **relevant** 的 active 规则：`Rule.to_dict()` + `active`、`applies_to_project`、`applies_to_agent`、`relevant` |
| `rule_summary` | `{active, relevant, allow, deny, grants}`（`active` = 全部 active；其余按 relevant 计） |
| `pending_approvals[]` | 当前查询范围（project/agent 过滤）的待审批，**最多 100 条**；紧凑视图，**不含 `preview`/`preview_full`**；`scope` 字符串经 `redact_text` 脱敏并截断；含 `age_ms`/`expires_in_ms` |
| `pending_count` | 过滤后的待审批总数（未截断） |
| `project` | 无项目时为 `null`；否则见下 |
| `agent` | 无 agent 时为 `null`；否则见下 |

`project`：

```
id, name, status, workspace, workspace_mode (managed|attached-ro|attached-rw),
external, attached,
writable, read_only, read_only_reason (attached-ro|archived|null),
workspace_exists, workspace_writable,       // 文件系统 os.access(W_OK) 尽力检测，不写探针文件
blocked_tools,                              // 只读时为 ["fs.write","fs.delete","shell.exec"]，否则 []
rules[], allow_rules[], deny_rules[], rule_counts{allow,deny,total},
pending_approvals[], pending_count,         // 该项目全部待审批（不按 agent 再过滤）
agents[]                                    // 非 dead 的 Agent：id/role/display_name/status/pending_approvals
```

`agent`：

```
id, display_name, role, role_display, role_description, status,
project_id, task_id, principal (= id),
tools[] (= 该角色工具表), tool_summary (= 角色 summary),
writable, read_only,                        // 来自项目；无项目时 null
pending_approvals[], pending_count,         // principal == agent id 的待审批（全项目/全量）
matched_rules[],                            // applies_to_agent 且（有项目时）applies_to_project
recent_events[]                             // 最多 10 条，见下
```

`recent_events[]`（来自 `app.eventlog.query`，限量 10，最新在前）：

- 取 `tool.denied`（`eventlog.query(agent_id=...)`，匹配 `agent:<id>`/`data.agent_id`）；
- 取 `capability.pending` / `capability.failed` 与 `approval.*`（`approval` 前缀），
  再按 `data.principal == agent.id`（或 `data.request.principal`）过滤；
- 每条：`seq/ts/type/kind/tool/capability/request_id/principal/risk/decision/by/status/reason/project_id/age_ms`；
  `kind` 映射：`denied`、`capability_pending`、`capability_failed`、`approval_requested`、
  `approval_decided`、`approval_auto`、`approval_expired`、`approval_timeout`；
- **不含** `preview`/`preview_full`/命令正文；`reason` 经 `redact_text` 后截断 200 字。

### 规则相关性判定（只做展示归类，不参与策略判定）

- `applies_to_project`：
  - 规则 `scope.project_id` 存在 → 仅等于该项目时 true；
  - 否则 `scope.path_prefix` / `scope.path` 与项目 workspace 有包含/被包含关系时 true；
  - 否则 `scope.path_glob` 用固定前缀做重叠判断；
  - 其余（如 `command_regex` / `domain` / 空 scope）视为全局规则 → true。
- `applies_to_agent`：`fnmatch(agent.id, rule.principal)` 且（`rule.capability=="*"` 或
  该能力出现在 **该 agent 所属角色** 的工具表里）。
- `relevant = applies_to_project && applies_to_agent`（未传对应过滤时该侧视为 true）；
  无任何过滤时 `rules` 返回全部 active 规则。
- 注意：`fnmatch` 与 `PolicyEngine._matching_locked` 使用同一匹配函数；agent 视角下
  `agent-coder-*`、`*`、精确 `agent-coder-1` 均可匹配。

### 默认结果语义（为什么 UI 可信）

- `default_outcome` 按"**工作区内典型 scope**"的静态风险 + `security` 默认值计算，
  刻意复用与 `PolicyEngine._default` 相同的规则：
  low → `auto_allow_low ? allow : ask`；medium → `medium_default`；high → `high_default`。
  `test_default_outcomes_agree_with_policy_engine` 对 `CAPABILITIES` 全部 21 项逐一
  调用真实 `app.policy.evaluate("agent-coder-1", cap, representative_scope)` 比对
  `outcome` 与 `risk`（默认配置）。
- **动态升级不由本视图重算**（例如 `fs.write` 在 workspace 外升 high、危险 shell
  命令升 high、`net.fetch` 访问私网升 high）；UI 文案使用"默认"措辞，详见残余风险。
- **配置级硬拦截**：`security.allow_shell=false` 时，`shell.exec` 在
  `ToolExecutor._prepare` 就被拒绝（早于 policy/审批，任何 allow 规则都无法覆盖），
  因此视图报 `default_outcome="blocked"` / `blocked_by_config=true`（角色工具、
  action `shell`、`capabilities[shell.exec]` 一致），而不是 `ask`/`deny`。
- **只读工作区硬拦截**：`attached-ro`（以及 chat 侧的 `archived`）由
  `ToolExecutor._prepare` 在审批前直接拒绝 `fs.write`/`fs.delete`/`shell.exec`；
  视图在 `project.blocked_tools` 给出清单，UI 在卡片/派工/项目详情将其显示为
  "只读项目：直接拒绝"。

### 示例响应（真实隔离 App 运行截取，省略部分 roles/tools 与长路径）

```json
{
  "ok": true,
  "data": {
    "schema": "stackflow.permissions/v1",
    "generated_at": 1797475733819,
    "filters": {"project_id": "p-1", "agent_id": "agent-coder-1"},
    "defaults": {"low": "allow", "medium": "ask", "high": "ask"},
    "security": {
      "auto_allow_low": true, "medium_default": "ask", "high_default": "ask",
      "allow_shell": true, "allow_shell_scope": "agents_and_operator",
      "allow_private_network": false, "sandbox": "off",
      "sandbox_allow_network": false, "approval_ttl_s": 300, "grant_ttl_s": 3600,
      "shell_timeout_s": 60, "shell_max_timeout_s": 600, "workspace_git": false,
      "operator": {
        "shell_commands": ["git", "python3", "pytest", "ls", "cat", "grep", "find", "wc", "head", "tail", "sed", "pwd", "rm"],
        "max_tool_steps": 12, "repeat_call_limit": 1, "shell_timeout_s": 120.0,
        "shell_max_output_bytes": 65536, "max_tool_result_chars": 65536
      }
    },
    "roles": [
      {
        "name": "coder", "display": "编码工人", "description": "写代码/文档，跑语法自检并登记产物",
        "color": "#7bd88f", "ephemeral": true, "can_spawn": false, "default_task_role": true,
        "summary": {
          "tool_count": 12, "auto_allow": 10, "needs_approval": 2,
          "denied_by_default": 0, "blocked_by_config": 0, "policy_supported": 12, "unsupported": 0,
          "risk_counts": {"low": 10, "medium": 1, "high": 1},
          "actions": {"read": "allow", "write": "ask", "delete": "none", "shell": "ask",
                      "net": "none", "spawn": "none", "kill": "none", "project_update": "none",
                      "memory_write": "none", "capability": "allow"}
        },
        "tools": [
          {"name": "fs.read", "capability": "fs.read", "risk_hint": "low", "risk": "low",
           "default_outcome": "allow", "allowed": true},
          {"name": "fs.write", "capability": "fs.write", "risk_hint": "medium", "risk": "medium",
           "default_outcome": "ask", "allowed": true},
          {"name": "shell.exec", "capability": "shell.exec", "risk_hint": "high", "risk": "high",
           "default_outcome": "ask", "allowed": true}
        ]
      }
    ],
    "capabilities": [
      {"name": "shell.exec", "risk": "high", "description": "执行命令（危险模式升 high）",
       "default_outcome": "ask", "auto_allow": false, "needs_approval": true,
       "denied_by_default": false, "blocked_by_config": false, "blocked_in_read_only": true,
       "tools": ["shell.exec"], "allow_rules": 0, "deny_rules": 0},
      {"name": "fs.write", "risk": "medium", "description": "写文件（workspace 外升 high）",
       "default_outcome": "ask", "auto_allow": false, "needs_approval": true,
       "denied_by_default": false, "blocked_by_config": false, "blocked_in_read_only": true,
       "tools": ["fs.write"], "allow_rules": 1, "deny_rules": 0}
    ],
    "unregistered_capabilities": [],
    "rules": [
      {"id": "rule-0f6fddc392", "effect": "allow", "capability": "fs.write",
       "principal": "agent-coder-*", "scope": {"project_id": "p-1", "path_prefix": ".../p-1/workspace"},
       "risk_max": "medium", "expires_at": null, "uses_left": null, "note": "auto write",
       "source": "rule", "created_by": "operator", "created_at": 1797475733813,
       "active": true, "applies_to_project": true, "applies_to_agent": true, "relevant": true}
    ],
    "rule_summary": {"active": 1, "relevant": 1, "allow": 1, "deny": 0, "grants": 0},
    "pending_count": 1,
    "pending_approvals": [
      {"id": "apr-f8f63bd567", "principal": "agent-coder-1", "capability": "shell.exec",
       "risk": "high", "scope": {"project_id": "p-1", "cwd": ".../p-1/workspace",
       "command": "python3 -m py_compile a.py"}, "reason": "compile check",
       "project_id": "p-1", "task_id": null, "status": "pending", "mode": null,
       "created_at": 1797475733808, "expires_at": 1797476033808,
       "age_ms": 12, "expires_in_ms": 299988}
    ],
    "project": {
      "id": "p-1", "name": "示例项目", "status": "active",
      "workspace": ".../projects/p-1/workspace", "workspace_mode": "managed",
      "external": false, "attached": false, "writable": true, "read_only": false,
      "read_only_reason": null, "workspace_exists": true, "workspace_writable": true,
      "blocked_tools": [], "rule_counts": {"allow": 1, "deny": 0, "total": 1},
      "pending_count": 1,
      "agents": [{"id": "agent-coder-1", "role": "coder", "display_name": "Coder · 工人 1",
                  "status": "working", "pending_approvals": 1}]
    },
    "agent": {
      "id": "agent-coder-1", "display_name": "Coder · 工人 1", "role": "coder",
      "role_display": "编码工人", "status": "working", "project_id": "p-1",
      "principal": "agent-coder-1", "writable": true, "read_only": false, "pending_count": 1,
      "recent_events": [
        {"seq": 25, "ts": 1797475733819, "type": "tool.denied", "kind": "denied",
         "tool": "shell.exec", "capability": "shell.exec", "request_id": null,
         "principal": null, "risk": null, "decision": null, "by": null, "status": null,
         "reason": "denied by rule r-1", "project_id": "p-1", "age_ms": 1},
        {"seq": 23, "ts": 1797475733813, "type": "approval.requested", "kind": "approval_requested",
         "tool": null, "capability": "shell.exec", "request_id": "apr-f8f63bd567",
         "principal": "agent-coder-1", "risk": "high", "decision": "pending", "by": null,
         "status": "pending", "reason": null, "project_id": "p-1", "age_ms": 7}
      ]
    }
  }
}
```

`attached-ro` 示例关键字段（`GET /api/permissions?project_id=p-attached`）：

```json
"project": {
  "workspace_mode": "attached-ro", "external": true, "attached": true,
  "writable": false, "read_only": true, "read_only_reason": "attached-ro",
  "workspace_exists": true, "workspace_writable": true,
  "blocked_tools": ["fs.write", "fs.delete", "shell.exec"]
}
```

切换为 `attached-rw` 后：`writable=true, read_only=false, read_only_reason=null,
blocked_tools=[]`；archived 项目：`read_only_reason="archived"` 且 `blocked_tools`
同样为三项。

### Secrets 处理

- 只从 `app.config.security` / `app.config.operator` 复制白名单字段（见上表）；
  **不返回** `llm.api_key`、`web.users[].token_sha256`、`web.tls_key`、
  `mcp` token/header、`pi.env` 等。
- 待审批 `scope` 中的字符串（shell command / path / url 等）经 `redact_text`
  脱敏并截断 300 字；`reason` 同样脱敏；**完全不输出** `preview` /
  `preview_full`（保留在 `/api/approvals/{id}` 详情端点）。
- 事件摘要只输出结构化字段与脱敏后的 `reason`，不输出 `preview` 或命令正文。
- 测试 `test_security_defaults_are_allowlisted_and_leak_no_secrets`、
  `test_approval_scope_secrets_are_redacted`、`test_agent_view_tools_pending_and_recent_events`
  以真实敏感字符串（API key、viewer digest、TLS key、Bearer 命令）断言响应 JSON
  不包含它们。

## 2. UI 位置

### 2.1 Agent 对话侧栏 "权限" 卡片

- 位置：`#/agents/:id` → 右侧 `LayoutPanel` 侧栏，`ProjectCard` 之后、
  `TaskCard` 之前（`ChatView.tsx` `aside`）。
- 组件：`webui/src/screens/agents/PermissionsCard.tsx`；数据 hook：
  `useAgentPermissions.ts`（独立请求 `GET /api/permissions?agent_id=<id>`，
  不阻塞/不依赖 `useAgentChat` 的 thread 请求；失败只 `console.warn`，
  不弹 toast、不抛出、不阻塞发消息）。
- 内容：
  - **角色工具**：`tools_count` 徽标；`低风险自动放行`（success badges）、
    `仍需人工审批`（warning badges）、`只读项目：直接拒绝`、`配置已禁用`、
    `策略未注册` 分组。
  - **项目访问**：`可写`/`只读` + 模式（托管目录/外部目录·只读/外部目录·可写）+
    只读/可写说明。只读项目下，`fs.write`/`fs.delete`/`shell.exec` 从"需审批"
    改标为"只读项目：直接拒绝"。
  - **本 Agent 待审批**：实时数量来自 `chat.pendingApprovals.length`
    （store/SSE，而非一次性 fetch，避免审批决定后计数滞后）；
    两个跳转按钮：`审批中心` → `#/approvals`，`权限设置` → `#/settings`。
  - 端点失败/加载中：显示 `agents.perms.unavailable` / `agents.perms.loading`，
    待审批计数与跳转仍可用。
- 刷新：页面头部刷新按钮同时调用 `chat.reload()` 与 `permissions.reload()`；
  切换 agent 时 hook 重置并重新请求。
- 既有 `ApprovalsCard` 保留未动（不改变原有布局/行为）。

### 2.2 派工弹窗（`SpawnDialog.tsx`）

- 位置：`ROLE_ORDER` 角色选择器 + 项目/任务选择器下方的 `Card`；仅选中角色后显示。
- 数据：弹窗打开时请求 `/api/permissions`（取全部角色矩阵）；选中项目后带
  `project_id` 重新请求（取项目读写模式）；失败 `console.warn` 并显示
  `agents.spawn.perms.unavailable`，不影响提交派工。
- 内容：
  - 角色工具总数、`自动放行 {auto} 项 · 需审批 {approval} 项`；
  - 逐行动作：读/写/删/执行命令/联网/派工/终止/修改项目/写记忆/调用能力；
    默认结果徽标（自动放行 / 需人工审批 / 默认拒绝 / 配置已禁用）；
  - 选择项目后：
    - 只读项目（attached-ro / archived）：Banner 说明"写文件与 shell 会被直接
      拒绝，不会弹出审批"；动作表中 write/shell/delete 改标"只读项目：直接拒绝"；
    - 可写项目：提示"写文件与 shell 仍需按规则审批，高风险动作必须人工放行"。

### 2.3 项目详情 "Agent 权限" 区块（`ProjectDetail.tsx`）

- 位置：`#/projects/:id` 内容区，`HealthPanel` 之后、`本项目 Agent` 之前（独立
  section + `Divider`）；标题 `Agent 权限`，右侧按钮 `查看审批规则`
  （→ `#/approvals`）与 `查看安全设置`（→ `#/settings`）。
- 数据：`api.getPermissions({ projectId: id })`，随 `refreshAll` 一并刷新
  （例如切换 attached-ro/rw 后立即更新）；请求失败只 `console.warn`，
  保留项目卡上的工作区模式信息并显示 `prj.perms.unavailable`。
- 内容：
  1. **工作区访问**：`Agent 可写/只读` + 模式徽标；`attached-ro` 显示
     `prj.perms.readonly.attached_ro`（明确"Agent 只能读；写文件、删除与 shell
     会被直接拒绝，不会进入审批"）；archived 显示对应文案；可写模式显示
     managed / attached-rw 说明；文件系统不可写时显示告警；
     待审批数（本项目）。
  2. **安全默认值**：`低风险 {low} · 中风险 {medium} · 高风险 {high}` + `shell 沙箱：{mode}`。
  3. **生效中的放行 / 拒绝规则**：条数徽标；前 5 条 `allow/deny` 规则（能力名 +
     主体/范围/备注摘要，`scope` 展开并截断）；为空时说明"低风险只读自动放行，
     其余按默认值审批"；超过 5 条提示剩余数量并引导到审批规则页。
  4. **仍需人工审批 / 受限的能力**：取 `capabilities` 中有 Agent 工具且非
     `auto_allow` 的项（shell.exec / fs.write / fs.delete / net.fetch /
     agent.spawn / agent.kill / project.update / project.archive / data.write 等），
     显示风险、默认结果；只读项目下涉及 `blocked_tools` 的能力改标
     `只读项目：直接拒绝`；若存在 `unregistered_capabilities`，额外显示
     warning Banner（当前为 0，`capability.call` 已由 task-1 注册为 low）。
  5. 失败/加载中：已加载的读写模式仍显示（来自项目卡），权限明细位置显示
     `prj.perms.loading` 或 `prj.perms.unavailable`。

### 2.4 i18n

- 全部写入既有屏幕字典：`webui/src/i18n/keys/agents.ts`（`agents.perms.*` +
  `agents.spawn.perms.*`）与 `webui/src/i18n/keys/projects.ts`（`prj.perms.*`），
  `zh`/`en` 一一对应；未新建 keys 文件、未改 `pi.ts` / `extra.ts`。
- `permissions.ts` 中的 `ACTION_KEYS`/`OUTCOME_KEYS` 只引用这些键，无硬编码中文。

## 3. 测试与证据

### 3.1 必跑命令（本机执行结果，2026-12-17）

```console
$ python3 -m py_compile stackflowos/permission_view.py stackflowos/web/api.py
PY_COMPILE_OK

$ python3 -m pytest -q tests/test_front_i18n.py tests/test_front_permissions.py tests/test_web_permissions.py
.....................................                                    [100%]
37 passed in 6.56s

$ cd webui && npx tsc -b --noEmit
TSC_OK
```

补充验证（未运行全量 pytest）：

```console
$ python3 -m pytest -q tests/test_front_session_llm.py tests/test_front_units.py tests/test_web.py tests/test_web_validation.py
...................................................                      [100%]
51 passed, 20 subtests passed in 0.30s

$ cd webui && npx vite build --outDir /tmp/sfo-webui-perm-check --emptyOutDir
✓ built in 3.04s          # 仅构建到 /tmp 验证 bundle，未写 webassets，随后删除
```

### 3.2 `tests/test_web_permissions.py`（15 个用例）

- `PermissionsApiTests`（14）：真实 `App` + `WebAPI`（临时 state、空 skills/plugins/mcp、
  植入敏感 config；1 个 managed 项目 + 1 个 attached-ro 项目 + 1 个过滤用项目；
  coder/tester/architect/other-coder 四个 Agent；4 条 pending 审批）。
  - 角色矩阵与 `ROLES`/`TOOLS` 一致、`project.delete` 不被任何角色允许、角色
    summary 计数自洽；
  - `CAPABILITIES` 全 21 项 `default_outcome`/`risk` 与真实 `PolicyEngine.evaluate`
    逐一比对一致（含 `capability.call`）；
  - security 字段白名单 + 6 类敏感值不泄露 + 审批 scope 密钥脱敏 + 无 preview；
  - project/agent 双过滤、`pending_count`、`project.agents[].pending_approvals`；
  - attached-ro 字段/`blocked_tools`、切换 attached-rw、managed、archived；
  - 规则相关性：项目/路径/全局/过期/主体/能力过滤、`rule_summary`、
    `capabilities[].allow_rules/deny_rules`、审批生成 grant 规则并消解 pending；
  - agent 视角：tools/tool_summary/pending/recent_events（含 `tool.denied`、
    `approval_requested`、`capability_pending`，排除他人事件，脱敏、无 preview、
    最新在前、限 10 条）；
  - 坏参数/404/viewer 可读/空白过滤；
  - 只读性：调用前后 rules、pending approvals、agents、`eventlog.last_seq` 不变；
  - 纯函数 `build_permission_view(..., now_ms=...)` 可注入时钟。
- `PermissionsStrictConfigTests`（1）：`auto_allow_low=false`、medium/high 默认 deny、
  `allow_shell=false`、`sandbox=bwrap`、自定义 `operator.shell_commands`：
  默认值/工具/能力与策略一致；`shell.exec` 报 `blocked`/`blocked_by_config`
  且 action shell 为 `blocked`、coder summary 计数自洽；策略层对 shell 的默认
  结果仍是 `deny`（配置硬拦截优先于策略，已注明）。

### 3.3 `tests/test_front_permissions.py`（15 个用例）

文本级守卫（不运行 React 树，沿用 `tests/_frontend.py`）：
- client 端 `getPermissions` 为纯 GET 且带 `project_id`/`agent_id`；
- 权限 UI 文件不出现 `createRule/deleteRule/decideApproval/patchConfig`（只读）；
- ChatView 侧栏挂载 `PermissionsCard`、实时 pending、两个跳转、刷新联动；
- 卡片含工具分组/项目访问/待审批/跳转；hook 独立请求、`console.warn` 降级、
  无 toast/throw；卡片无 toast/throw 且始终渲染；
- SpawnDialog 选择角色后展示摘要、随项目 refetch、只读项目改标拒绝、失败不弹错；
- ProjectDetail 区块、attached-ro/archived 文案、只读拒绝覆盖、需审批能力过滤、
  规则/能力字段、`permissionsSection` 实际渲染、刷新联动、无 toast 降级；
- 两个 normaliser 字段完整；
- `agents.perms.*`/`agents.spawn.perms.*`/`prj.perms.*` 中英键齐全、被屏幕源码引用、
  关键文案英译非中文、所有新 `t('...')` 字面量均能在合并字典解析、未新增 keys 文件；
- `test_front_i18n.py` 同时保证全量字面量键可解析、字典 zh/en 对齐与未使用键预算。

## 4. 发现与残余风险

### 4.1 已确认的行为事实（未改策略，仅如实展示）

1. **`security.allow_shell=false` 是全局硬拦截**：`ToolExecutor._prepare` /
   `_shell_exec` 在审批前拒绝 worker 的 `shell.exec`，`session/operator.py`
   也拒绝助手 shell；任何 allow 规则都无法覆盖。因此视图把 `shell.exec` 标为
   `blocked`/`blocked_by_config`（而非 `ask`/`deny`），并输出
   `security.allow_shell_scope="agents_and_operator"`。这是本任务中修正的一个初始误判（最初
   误以为只影响 operator shell，经核实基线 `agents/tools.py:1112/1563` 后改正）。
2. **`attached-ro` 的写/删/shell 拒绝发生在执行器而非策略层**：策略
   `evaluate("fs.write", 工作区内)` 仍返回 `ask`（风险 medium）；真正拦截在
   `ToolExecutor._prepare`（`read_only and name in (fs.write, fs.delete, shell.exec)`），
   因此不会弹审批。视图用 `project.blocked_tools` 与 UI 文案准确表达"直接拒绝，
   不进入审批"；直接调策略层或只看审批队列的人可能误以为会弹审批——这是本次
   可见性修复的核心目标之一。实测（attached-ro 项目、默认配置）：
   `fs.read → allow(low)`、`fs.write → ask(medium, default:medium)`、
   `shell.exec → ask(high, default:high)`；实际执行器对后两者在 RPC 审批前即拒绝。
3. **`capability.call` 在基线未注册**：基线 `CAPABILITIES` 无此项，策略会抛
   `unknown capability`；task-1（agent-runtime）已在本轮将其注册为 low 风险
   元能力（`security/capabilities.py`）。视图对此保持健壮：若能力未注册，
   `unregistered_capabilities` 列出并在工具上标 `policy_supported=false` /
   `default_outcome="invalid"`；当前为 `[]`。若后续能力表回退，视图会显式告警
   而不是崩溃或隐藏工具。
4. **`projects/health.py` 已提示 `allow_shell=false` 会限制需自检命令的角色**；与本
   视图展示一致。

### 4.2 残余风险 / 未覆盖

- **`default_outcome` 是静态默认，不是实时判定**：以工作区内典型 scope 计算；
  具体调用可能因 scope 升级风险（workspace 外路径、危险 shell 命令、私网 URL）
  或生效规则而不同。UI 使用"默认"措辞；未逐 scope 预演。要精确到某次动作，
  仍需看审批弹窗/审批详情（含 `policy.matched_rule`）。
- **`allow_shell=false` 时规则仍可能显示**：`rules[]` 如实列出 active 规则（即使
  该能力已被配置禁用）；UI 在只读/配置禁用时以 `blocked`/`blocked_by_config`
  覆盖显示，但规则列表本身未隐藏，可能让用户疑惑"为什么有 allow 规则还被拒"。
  已在项目详情能力区文案说明"配置禁用的能力即使有规则也会被直接拒绝"。
- **规则相关性是启发式**：无 `project_id`/路径约束的规则（`command_regex`、
  `domain` 等）视为全局相关；`path_glob` 仅按固定前缀判断；极端自定义 glob
  可能被多标/少标 `relevant`，但不影响策略判定本身。
- **`workspace_writable` 为 `os.access(W_OK)` 尽力检测**：只读端点不写探针文件；
  root 运行或 ACL/只读挂载等情况下可能与实际写入结果有偏差；真正写入仍以执行器
  结果为准。
- **`project.agents` 只排除 `dead`**（与 `project_card` 一致），包含 done/blocked/
  failed 终态 Agent；pending 计数通常为 0（终态时会取消），但极端残留可能显示。
- **限量**：`pending_approvals` 最多 100 条/视角（`pending_count` 精确）；
  `recent_events` 最多 10 条；`_all_pending` 单次最多扫描 10000 条；事件扫描
  受 `EventLog.query` 的 `limit`/`query_max_scan_*` 约束（极端历史长度下旧事件
  可能不在摘要内）。
- **无 `project_id` 且 `approval.project_id` 为空的历史审批**不会出现在项目视图
  （按 `_approval_project`：`request.project_id` 或 `scope.project_id`）。
- **UI 未消费 `agent.recent_events`**：API 已提供（供后续/其他调用方），当前三处
  UI 以角色工具、项目模式、待审批数为主；"最近拒绝/审批事件"未在侧栏渲染。
- **多处同名 pending 展示**：ChatView 侧栏同时保留既有 `ApprovalsCard` 与新
  `PermissionsCard` 的待审批行（前者保留原行为，后者满足权限卡需求）；未删旧卡
  以避免改变既有布局。
- **未运行全量 pytest**（按任务约束）；未改 README（由 lead 统一补充）；未重新
  构建/覆盖 `stackflowos/webassets/**`（lead 统一构建后 UI 才能在现有 GUI 生效）。
- **并发协作**：本任务期间 `stackflowos/session/agent_chat.py` 曾短暂出现
  SyntaxError（由 task-1 负责，已修复）、`app.py` 曾处于 mid-edit（task-2），
  均未由本任务修改；最终验证基于修复后的工作树。

## 5. 交接建议

- **lead**：统一重建 webassets 后，在浏览器验证 `#/agents/:id`（权限卡片）、
  `#/agents` → 派工弹窗、`#/projects/:id`（Agent 权限区块）；README 权限小节可加
  一句指向这三处可见性入口。
- **后续可选**：若希望"最近拒绝/审批事件"也出现在侧栏，可直接复用
  `agent.recent_events`（已脱敏、限量）；若希望更精确的"某动作会不会被放行"，
  可在审批规则页/动作预演中复用 `permission_view` 的规则相关性辅助函数，但仍需
  保证不绕过 `PolicyEngine` 的实时判定。
