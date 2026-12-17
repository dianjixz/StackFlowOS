# repair-agent-runtime（task-1）交接说明

范围：Agent 运行时工具名回译、`capability.call` 审批桥、t-23 R1–R4 提示词/文档/防回归。基线 `52f3f24`，分支 `feat/chat-rolling-summary`。未做任何 git 写操作，未运行全量 pytest，未触碰 `stackflowos/webassets/**`。

## 1. 改动文件

| 文件 | 改动 |
|---|---|
| `stackflowos/ai/llm.py` | 新增 `LLMBrain._resolve_tool_name`；原生 `_parse_tool_call` 与文本 JSON `_parse` 共用回译；未知工具错误保留可用列表并提示“工具名必须带点号” |
| `stackflowos/ai/prompts.py` | JSON 动作协议增加“工具名必须带点号（fs.read / shell.exec / project.health），不要用下划线写法” |
| `stackflowos/agents/tools.py` | `get_tool` 执行入口接受内部点号名与 wire-safe 名；`shell.exec` 描述补字面控制符与 BAD_REQUEST；`task.update` 描述补“status=todo 释放认领”；`capability.call` 描述/risk_hint 与低风险元能力对齐 |
| `stackflowos/agents/roles.py` | 新增 `_SHELL_COMMAND_CONTRACT`，注入 coder/tester 提示（禁止控制符、3 条等价替换、带点号工具名）；lead 提示补带点号工具名与 blocked 重派流程 |
| `stackflowos/security/capabilities.py` | 注册 `capability.call` 为 low 风险元能力（scope：`name, project_id, task_id`） |
| `stackflowos/session/agent_chat.py` | 文本 JSON 路径用 `internal_tool_name` 回译后再做角色允许集判断；未知工具/越权工具反馈区分并给出点号名提示 |
| `stackflowos/session/chat.py` | 操作员助手文本 JSON 路径按 `tool_names()` 回译 wire-safe 名（`unit_list`→`unit.list`、`shell_exec`→`shell.exec`）；未知名仍透传给 `OperatorTools` 报 `UNKNOWN_TOOL` |
| `docs/t-23-shell-composition-decision.md` | 状态改为“已按方案 B 实施，待评审”，补批准来源、R1–R4 实施与验证索引 |
| `docs/t-23-patch-ready.patch` | 删除（措辞与现有代码不一致的过期补丁） |
| `docs/architecture.md` | §6.1 能力表新增 `capability.call` 行与风险说明；§8.4 补工具名 wire-safe/内部点号双向翻译说明 |
| `tests/test_llm_tool_name_fallback.py`（新） | 文本 JSON wire-safe 回译、未知工具提示、执行入口回译、全工具 round-trip |
| `tests/test_t23_prompt_contract.py`（新） | R4：断言 `shell.exec` 描述含禁止措辞、coder/tester/lead 提示与 `task.update` 描述不回退 |
| `tests/test_security.py` | `EXPECTED_CAPABILITIES` 加 `capability.call`；新增风险/policy/broker 接受测试 |
| `tests/test_agent_reviewer.py` | 新增 `capability.call` 审批请求使用已注册元能力且仍到达 hub 桥的测试 |
| `tests/test_agent_tools.py` | 新增执行入口接受 wire-safe 名（`fs_list`/`shell_exec`）的测试 |
| `tests/test_agent_chat.py` | 新增文本 JSON wire-safe 名（`fs_read`）与未知工具（`fs_nope`）回归 |
| `tests/test_chat_agent_loop.py` | 新增 legacy JSON `unit_list`→`unit.list` 与未知工具 `UNKNOWN_TOOL` 回归 |
| `tests/test_autonomy_config.py` | 断言 `capability.call` 可通过 autonomy 能力白名单校验 |

未改（按约束或经评估无需改）：`agents/brain.py`（MockBrain 不解析模型输出，无裸比对）、`session/operator.py`、`security/policy.py`、`app.py`、`projects/*`、`webui/**`、`pi_agent/**`。

## 2. 根因与修法

### 2.1 wire-safe 工具名回译（主根因）

- 根因：provider schema 必须是无点号的 `shell_exec` / `project_health` / `fs_read`；`LLMBrain._parse_tool_call` 已用 `internal_tool_name`，但文本 JSON 回退路径 `LLMBrain._parse` 直接拿 `payload["tool"]` 比对 `{spec.name}` 点号集合。模型看到原生 schema 后在文本 JSON 中回显 wire-safe 名，即连续报 `未知工具 'project_health'` / `未知工具 'shell_exec'`。
- 修法：`_resolve_tool_name` 统一回译（精确内部名优先、再按 `provider_tool_name` 匹配），原生与文本两路径共用；未知错误含 `可用：[...]` 与“工具名必须带点号（如 'fs.read'、'shell.exec'）”提示。`agents/tools.py::get_tool` 作为执行边界也接受两种写法，避免其他调用方回显 provider 名时失败。
- 排查其他入口（经 Lead 授权后一并修复）：
  - `session/agent_chat.py` 文本 JSON：`_parse_action` 后先 `internal_tool_name(name, allowed)` 再判允许集；`shell_exec` 等真实工具若该角色无权限，反馈“工具 'shell.exec' 不在你的角色工具集里”；真正未知名反馈“未知工具 ... 请用带点号的内部名（如 fs.read / shell.exec）”。
  - `session/chat.py` 操作员助手文本 JSON：`internal_tool_name(raw_name, known)` 映射到 operator 目录；未知名原样进入 `OperatorTools.run`，仍返回 `UNKNOWN_TOOL` 与 supported 列表，不会静默通过。
  - `session/operator.py` 原生路径原本已用 `internal_tool_name`，未改。

### 2.2 `capability.call` 审批桥

- 根因：`ToolExecutor.run` 对每个工具按 `spec.capability` 走审批；`capability.call` 的 capability 字面量不在封闭的 `CAPABILITIES` 表，`ApprovalBroker.request` → `PolicyEngine` → `get_capability("capability.call")` 抛 `BAD_REQUEST: unknown capability: 'capability.call'`，请求在到达 hub 桥之前就失败（复现 `review/t-13-review.md`）。
- 评估：worker 侧无法按“目标能力”审批（worker 不知道 hub 能力目录映射）；跳过外层审批会破坏所有工具都走审批/审计的不变量。因此采用“注册低风险元能力 + hub 侧继续强制目标审批”。
- 修法：`CAPABILITIES["capability.call"] = low`（scope `name, project_id, task_id`）；`ToolSpec` 描述明确“低风险元能力，最终审批由 hub 按目标能力强制执行”，`risk_hint` 同步为 `low`。
- 安全边界未削弱：
  - hub `capabilities.call_capability` 仍对目标能力执行 `ensure_approved`（fail-closed，pending/denied/expired 均不可执行）；
  - 内置工具经 `capability.call` 仍被 `call_capability` 拒绝（`built-in tool; the worker executor handles it`）；
  - `security/policy.py` 与 `config._validate_autonomy` 共用同一 `CAPABILITIES` 表，已加测试验证规则/autonomy 白名单/broker 均接受 `capability.call`。

### 2.3 t-23 R1–R4

- R1：`roles.py` 新增 `_SHELL_COMMAND_CONTRACT`（一次一条简单命令；禁止 `| && ; > <` 反引号 `$()`；`grep|head`→`fs.read` 分页、`cat a && cat b`→两次 `fs.read`、`ls|wc -l`→`fs.list`；工具名带点号），注入 coder/tester；lead 提示补“工具名带点号”与“blocked 可重试任务先 `task.update patch {"status":"todo"}`（释放认领）再 `agent.spawn` 重派”。
- R2：决策文档状态/批准来源更新；删除过期 `docs/t-23-patch-ready.patch`。
- R3：证据见 §3（py_compile 通过、`TOOLS["shell.exec"].description` 原文、提示词长度）。
- R4：`tests/test_t23_prompt_contract.py` 固化禁止措辞、等价替换、带点号提示与释放认领描述。
- 补充：`tools.py` 的 `task.update` 描述补“status=todo 会释放认领（assignee 清空），除非显式指定 assignee”；语义实现由 orchestration（task-2）负责。

## 3. 测试与证据

```text
$ python3 -m py_compile stackflowos/agents/tools.py stackflowos/agents/roles.py \
    stackflowos/ai/llm.py stackflowos/ai/prompts.py stackflowos/session/agent_chat.py \
    stackflowos/session/chat.py stackflowos/security/capabilities.py && echo "py_compile: OK"
py_compile: OK

$ python3 -c 'from stackflowos.agents.tools import TOOLS; print(TOOLS["shell.exec"].description)'
在 workspace 内执行 shell 命令。一次只允许一条简单命令，禁止 | && ; > < 以及反引号、$() 等组合/重定向/命令替换操作符（会直接被拒绝，返回 BAD_REQUEST）；需要多步请分多次调用：grep 结果过长改用 fs.read 的 offset/max_bytes 分页，统计行数改用 fs.list，连续 cat 用多次 fs.read
```

提示词长度（`tests/test_llm.py` 要求 `<1200`）：lead=1071、coder=797、tester=755。

```text
$ python3 -m pytest -q tests/test_llm.py tests/test_provider_tool_names.py \
    tests/test_agent_reviewer.py tests/test_security.py tests/test_agent_tools.py \
    tests/test_brain_failure.py tests/test_llm_tool_name_fallback.py \
    tests/test_t23_prompt_contract.py tests/test_autonomy_config.py \
    tests/test_agent_chat.py tests/test_chat_agent_loop.py tests/test_operator.py \
    tests/test_units_capabilities.py tests/test_units_plugins.py \
    tests/test_units_mcp.py tests/test_feature_endpoints.py
236 passed, 104 subtests passed in 17.28s

$ python3 -m pytest -q tests/test_agent_runner.py tests/test_agent_limits.py \
    tests/test_agent_context.py tests/test_ai_tool_sequence.py \
    tests/test_operator_shell.py tests/test_chat_streaming.py \
    tests/test_chat_context.py tests/test_chat_routing.py
104 passed, 22 subtests passed in 5.06s
```

## 4. 残余风险 / 后续

1. **目标能力审批的重试链路未变**：`ToolExecutor._capability_call` 不向 hub 传 `approval_id`；hub 侧首次返回 `pending` 时 worker 映射为 `DENIED: capability ...`，人工批准后需模型再调用一次，由目标能力的 grant（一旦批准生成的 allow 规则）在同 scope 上自动匹配。若目标能力为 high/一次授权且 scope 变化，可能再次等待审批。本轮未扩大 schema 增加 `approval_id` 参数；如线上仍见反复 pending，建议另开任务给 `capability.call` 增加 `approval_id` 并透传。
2. **外层元审批的自动放行**：默认 `security.auto_allow_low=true` 会自动放行 `capability.call` 外层请求；若操作员设 `auto_allow_low=false`，外层也会要求审批（双重提示），这是严格模式的可接受代价，目标审批始终保留。
3. **内置工具不能经 `capability.call` 执行**：如 reviewer 试图用 `capability.call {name:"shell.exec"}` 取 shell，会被 hub 拒绝并映射为 `capability.call is unavailable ...`；这是有意的权限边界，不视为本次缺陷。
4. **文本 JSON 未知名提示**：`LLMBrain`、`agent_chat` 已给点号提示；`session/chat.py` 的未知名仍由 `session/operator.py` 返回 `UNKNOWN_TOOL` + supported 列表（`operator.py` 不在写域，未改其文案）。
5. **非标准别名**：只回译 `provider_tool_name` 的确定性下划线映射（`fs_read` 等）；模型自造别名（如 `read_file`）仍按未知工具拒绝。
6. **既有文档小差异**：`docs/architecture.md` §6.1 的 `project.access` 行是 operator 工具别名（映射到 `project.attach`），本就不在 `CAPABILITIES`；本次仅新增 `capability.call` 行，未改该既有行。
7. **未覆盖面**：`t-22`（i18n）由 pi-sessions 处理；全量 pytest、合并与 webassets 构建由 Lead 统一执行。`permissions` 已同步 `capability.call` 已注册（其 `_unregistered_capabilities` 诊断与 matrix/policy 一致性测试应随之通过）。

## 5. 交接

- 等待 Lead 全量回归与评审；本文档所列测试均已在当前工作树通过。
- 若需回退：本次改动均为独立小改动，可按文件级回退；`docs/t-23-patch-ready.patch` 为删除操作。
