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
3. **内置工具不能经 `capability.call` 执行**：如 reviewer 试图用 `capability.call {name:"shell.exec"}` 取 shell，会被 hub 拒绝；task-5 已把该错误映射为“内置工具请直接调用”提示（见 §6），这是有意的权限边界，不视为缺陷。
4. **文本 JSON 未知名提示**：`LLMBrain`、`agent_chat` 已给点号提示；`session/chat.py` 的未知名仍由 `session/operator.py` 返回 `UNKNOWN_TOOL` + supported 列表（`operator.py` 不在写域，未改其文案）。
5. **非标准别名**：只回译 `provider_tool_name` 的确定性下划线映射（`fs_read` 等）；模型自造别名（如 `read_file`）仍按未知工具拒绝。
6. **既有文档小差异**：`docs/architecture.md` §6.1 的 `project.access` 行是 operator 工具别名（映射到 `project.attach`），本就不在 `CAPABILITIES`；本次仅新增 `capability.call` 行，未改该既有行。
7. **未覆盖面**：`t-22`（i18n）由 pi-sessions 处理；全量 pytest、合并与 webassets 构建由 Lead 统一执行。`permissions` 已同步 `capability.call` 已注册（其 `_unregistered_capabilities` 诊断与 matrix/policy 一致性测试应随之通过）。

## 5. 交接

- 等待 Lead 全量回归与评审；本文档所列测试均已在当前工作树通过。
- 若需回退：本次改动均为独立小改动，可按文件级回退；`docs/t-23-patch-ready.patch` 为删除操作。

## 6. task-5 追补：原生工具调用参数包进 `{"args": ...}`（E2E 主因）

### 6.1 根因

- 原生 tool calling 的 `arguments` 应是工具 schema 的扁平字段，但 native 系统提示仍把 legacy `_ACTION_PROTOCOL`（`{"tool":...,"args":{...}}`）作为主协议，模型把 `{"args": {...}}` 又套进了 native 参数：
  - lead 的 `task_update` arguments=`{"args":{"task_id":"t-4","patch":{...}}}` → `_task_id_arg` 取不到 `task_id`，连续 6 次 `argument 'task_id' is required (agent has no task)` 后 `TOOL_LOOP` 停止；
  - `fs_list` arguments=`{"args":{"path":"artifacts"}}` → `path` 取不到，静默回退为 workspace 根；
  - `wait` arguments=`{"args":{"seconds":60}}` → `_wait_seconds` 取不到，默认 5.0s。
- 三个 native 调用点在执行前都没有解包逻辑：`LLMBrain._parse_tool_call`、`session/agent_chat.py` native 分支、`session/chat.py` native plan。

### 6.2 修法

- **纯函数** `stackflowos/ai/types.py::normalize_native_arguments(arguments, expected_names)`（并在 `ai/providers.py` 重导出）：
  - 工具 schema 不声明 `args`/`arguments` 时，单独一层的 `{"args": {...}}` / `{"arguments": {...}}` 视为 legacy 包装并解包，支持多层嵌套（最多 4 层）；合法扁平参数原样返回（副本）。
  - 工具自身声明了 `args`（当前仅 `capability.call` 的 `{name, args}`）时不盲目拆：`{"name":"x","args":{...}}` 保留；`{"args":{"name":"x","args":{...}}}`、`{"arguments":{"name":"x","args":{...}}}`、多包一层均解包为 `{"name":"x","args":{...}}`；`{"args":{"city":"HZ"}}` 这类明显是工具自有 `args` 对象的形态保留，缺 `name` 仍按必填报错。
  - 空 `args`（无参数工具，如 `unit.list`）包装也解包为 `{}`。
  - 非 dict 输入返回 `{}`；不修改入参。
- **三个 native 调用点统一接入**：
  - `ai/llm.py::LLMBrain._parse_tool_call`：按 `TOOLS[name].args` 归一化，保留未知工具与 `arguments 必须是对象` 原错误语义；真正缺必填参数仍由 `ToolExecutor` 报错。
  - `session/agent_chat.py` native 分支：按该 role 的 `ToolSpec.args` 归一化。
  - `session/chat.py` native plan：按 `OPERATOR_TOOLS[ALIASES.get(name, name)].args` 归一化；归一化后的扁平 args 同时写入 `tool_calls` 回显与执行调用；未知名仍交给 `OperatorTools` 返回 `UNKNOWN_TOOL`。
- **提示词去混淆**：
  - `ai/prompts.py` 新增 `_NATIVE_ACTION_PROTOCOL`；`tool_call_protocol(role, native=False)` 默认仍返回 legacy 协议（既有断言与 legacy provider 不变），`native=True` 时返回原生协议：明确 arguments 直接使用扁平字段、不要包在 `{"args": ...}`/`{"arguments": ...}`、不要再带 `tool` 字段；仅当无法使用原生调用时才退回 JSON 动作协议。
  - `ai/llm.py::_system` 按 `supports_native_tools` 选用 native/legacy 文本，不再在 native 提示里整段附带 legacy `_ACTION_PROTOCOL`。
  - `session/agent_chat.py::_system_prompt` 与 `session/chat.py::_llm_reply` 的 native 模式同样明确“扁平字段、不要包在 args 里”；legacy 模式保留 JSON 动作说明。顺带移除 `chat.py` 中原被立即覆盖的死 `system = (...)` 赋值，避免 legacy JSON 提示残留误导维护者。
- **配套改进（`agents/tools.py`）**：
  - `capability.call` 描述明确“只用于 MCP/插件/外部 provider 工具；不要用它调用内置工具（`fs.*` / `task.*` / `shell.exec` / `wait` 等），内置工具直接调用同名工具即可”；
  - `_task_id_arg` 报错改为提示“没有自己任务的 Agent（如 lead）必须显式传 `task_id`（例如 `{"task_id": "t-4"}`）”；
  - 当模型误用 `capability.call` 调内置工具、hub 返回 `... is a built-in tool` 时，worker 映射为“X 是内置工具，不能走 capability.call，请直接调用该内置工具”，而不是泛化的“桥不可用”。

### 6.3 新增/更新测试与证据

- `tests/test_native_arguments.py`（新）：
  - 纯函数：`task.update` / `fs.list` / `wait` 的 `args`/`arguments`/多层包装解包；`capability.call` 的扁平保留、单/双层包装展开与自有 args 不误拆；遍历 `TOOLS` + `OPERATOR_TOOLS` 全部工具断言单层/双层 wrapper 解包（共 75 subtests）。
  - LLMBrain native：`task_update`、`task_note`、`fs_list`、`wait`、`agent_spawn`、`capability.call`（3 种 wrapper 形态）解包并回写扁平历史；`wait` 归一化后 `_wait_seconds == 60.0`（不再回退 5.0）；缺 `task_id` 仍保留缺失状态；native/legacy 系统提示分别含原生扁平规则/legacy JSON 协议，legacy 不含原生提示、native 不含 legacy `{"tool": "fs.write"}` 示例。
  - ToolExecutor：wrapped `fs.list` 实际列出 `artifacts`（`note.txt`）；wrapped `wait` 打桩 `asyncio.sleep` 后 `waited_s == 60.0` 且 `sleep` 收到 60.0；wrapped `task.update`/`task.note`/`agent.spawn` 到达 sys RPC；wrapped `capability.call` 未误拆；缺 `task_id` 报错含 `{"task_id": "t-4"}` 提示且无审批 RPC；缺 `shell.exec.command` 仍报错；`capability.call` 误调内置工具给出直接调用提示；`capability.call` 描述含禁止内置工具措辞。
- `tests/test_agent_chat.py`：新增 native wrapped-args 回归（`fs_read` `{"args":{"path":"notes/a.txt"}}` 成功读文件、tool 结果含正文、回显扁平 args、native 系统提示含“扁平字段/不要包在”且无 legacy“系统只认 JSON 动作对象”）。
- `tests/test_chat_agent_loop.py`：新增 operator native wrapped-args 回归（`unit_list` `{"args":{"kind":"service"}}` → `filters == {"tier":"service"}`、回显扁平 args、native 系统提示含扁平字段规则）。

验证命令与结果：

```text
$ python3 -m py_compile stackflowos/ai/types.py stackflowos/ai/providers.py \
    stackflowos/ai/prompts.py stackflowos/ai/llm.py \
    stackflowos/session/agent_chat.py stackflowos/session/chat.py \
    stackflowos/agents/tools.py tests/test_native_arguments.py \
    tests/test_agent_chat.py tests/test_chat_agent_loop.py
py_compile: OK

$ python3 -m pytest -q tests/test_llm.py tests/test_provider_tool_names.py \
    tests/test_llm_tool_name_fallback.py tests/test_t23_prompt_contract.py \
    tests/test_agent_chat.py tests/test_chat_agent_loop.py \
    tests/test_agent_tools.py tests/test_native_arguments.py
134 passed, 161 subtests passed in 12.19s

$ python3 -m pytest -q tests/test_llm.py tests/test_provider_tool_names.py \
    tests/test_llm_tool_name_fallback.py tests/test_t23_prompt_contract.py \
    tests/test_agent_chat.py tests/test_chat_agent_loop.py \
    tests/test_agent_tools.py tests/test_native_arguments.py \
    tests/test_agent_reviewer.py tests/test_security.py tests/test_operator.py \
    tests/test_agent_runner.py tests/test_chat_context.py tests/test_chat_routing.py
243 passed, 178 subtests passed in 16.60s
```

### 6.4 残余风险

1. **包装形态边界**：只识别顶层为 `"args"`/`"arguments"` 的 dict 包装；若模型发出 `{"tool":"task_update","args":{...}}`（同时带 `tool` 字段）或 `{"args": ...}` 之外的自定义包装，则不会被解包，仍按普通参数处理并由工具校验报错/回退默认值。E2E 实证形态已覆盖。
2. **`capability.call` 的 `args` 歧义**：`{"args":{"name":...}}` 会按需求展开为 `{"name":...}`；若模型本意是把 `{"name":...}` 当工具自有 `args` 而漏传顶层 `name`，会被当成缺失 `args` 的合法调用。两者都是缺参/边界情况，不影响正常扁平与标准包装形态。
3. **原生工具名仍以 schema 为准**：native 提示中说明函数名如 `task_update`，而 legacy/执行入口使用点号内部名；两条路径的翻译与回译已在 task-1/task-5 覆盖，若模型在 native 调用中自造第三种名字仍会被判未知工具。
4. **未做全量回归**：仍按任务约束只跑相关测试，全量 pytest、合并与 webassets 构建由 Lead 执行；本次未做 git 写操作，未改 `docs/architecture.md`。
