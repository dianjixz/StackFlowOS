# t-23 组合命令（`|`、`&&`）卡死问题：选型与结论

状态：已按方案 B（工具契约明确禁止组合命令）实施，待评审

批准来源：用户本轮修复指令要求按 `review/t-23-review.md` 的 R1–R4 补齐；Lead
确认采用方案 B 并派发本任务（task-1）。该决定延续操作员此前“契约禁止、不放开管道”
的方向；未批准方案 A，`operator._validate_shell_command` 未做任何修改。最终合并仍由
操作员复核。

## 1. 事实证据（均在 workspace 内实测得到）

- `stackflowos/session/operator.py:642` `_validate_shell_command()` 使用
  `shlex.shlex(..., punctuation_chars=";&|<>`")`，凡出现纯控制符 token 或命令含 `$(`, 立即
  `raise BadRequest("shell control operators are not allowed; run one simple whitelisted command per call")`，
  并写入 `_log_shell` 审计（`approval: denied`）。
- 同一函数随后才做可执行名白名单（`operator.shell_commands`）与 `DANGEROUS_PATTERNS` 校验。
- `stackflowos/security/policy.py:461` `_match_key` 对 `command_regex` 使用 `re.fullmatch`；
  `:468` 调用 `_shell_control_ops(command)`，命中控制符且 `_pattern_allows_shell_controls(pattern)`
  为假时 fail-closed 拒绝匹配。
- `stackflowos/agents/tools.py:399` `_shell_chain_operators()` 仅为引号/转义感知扫描，
  `:481` `_shell_preview()` 把链式操作符列进审批预览。

## 2. 为什么出现「卡死」而不是报错

两条独立防线叠加：

1. 策略层（policy）先按规则匹配 -> 含链式符的规则不命中 -> 进入人工审批；
2. 执行层（operator）在审批通过后**仍然**会因控制符直接 `BAD_REQUEST`。

因此即使审批通过，组合命令也不可能成功；而审批本身会挂起 300 秒后 `expired`。
历史 18/23 条 `shell.exec` 审批 expired 的**主因**是规则尾锚写错（`([\s]|$)` -> `(\s.*)?$`，
涉及 rule-7d6eca41f3 / rule-6577e3d3d7 / rule-7ac0270c77），链式符只是第二重放大因素。

## 3. 方案对比

### 方案 A：policy.py 支持受限管道

- 仅放开 policy 层不够：`operator._validate_shell_command` 仍是硬拦截，必须一并改动，
  等于在审批网关后移掉一道 fail-closed 检查，安全面扩大（`$(...)`、重定向、`>` 写入、
  `|` 进 `sh` 皆需重新枚举）。
- 需要新增约束：各段 cwd 一致、`path_prefix` 落在项目 workspace 内、每段命中只读命令族、
  禁止 `>`/`<`/`>>`/反引号/`$(`、管道段数上限。
- 成本：policy + operator + 预览 + 测试（policy_matchers / approval_preview / autonomy_guardian）联动改动。

### 方案 B（已采用并实施）：在工具契约里明确禁止组合命令，并给出替代路径

- 与现状实现完全一致（operator 已 fail-closed），**零安全回归**，只改文档与提示词。
- 需要落地的三处措辞：
  1. 工具说明 `agents/tools.py:209` `_spec("shell.exec", ...)` 补充
     「一次只允许一条简单命令，禁止 `|` `&&` `;` `>` `<` 反引号 `$(`, 需要多步请分多次调用」；
  2. worker 系统提示中给出等价替换示例：
     - `grep -n foo f | head -20` -> 先 `grep -n foo f`，再用 `fs.read` 的 offset/max_bytes 分页；
     - `cat a && cat b` -> 两次 `fs.read`；
     - `ls | wc -l` -> 直接读 `fs.list` 返回的结构化列表。
  3. 错误信息保持现状（已足够明确），无需改动 operator.py。

## 4. 结论

- 采用 **方案 B**：卡死的根因是审批规则尾锚（已修）而非缺少管道能力；放开管道收益低、安全面大。
- 方案 A 未获批准；若将来要做，仍需先批准对 `operator._validate_shell_command` 的改动作业单，
  并满足第 3 节列出的 6 条约束。

## 5. 实施与验证（R1–R4）

- **R1（提示词）**：`agents/roles.py` 的 coder/tester 系统提示已补“一次一条简单命令、
  禁止 `| && ; > <` 反引号 `$()`、多步分多次调用”与三条等价替换示例
  （`grep|head` → `fs.read` 分页；`cat a && cat b` → 两次 `fs.read`；
  `ls | wc -l` → `fs.list`），并提示工具名带点号；lead 提示补了带点号工具名与
  “blocked 可重试任务先置 `todo`（释放认领）再重派”。
- **R2（文档与过期补丁）**：本文件状态与批准来源已更新；过期的
  `docs/t-23-patch-ready.patch` 已删除（其措辞与实际代码不一致，当前以
  `agents/tools.py` / `agents/roles.py` 为准）。
- **R3（验证证据）**：见 `docs/team/repair-agent-runtime.md` §证据；包含
  `python3 -m py_compile` 通过输出与 `TOOLS["shell.exec"].description` 原文。
- **R4（防回归测试）**：`tests/test_t23_prompt_contract.py` 断言 `shell.exec` 描述
  含禁止措辞，且 coder/tester/lead 提示与 `task.update` 描述不被删改。

## 6. 未覆盖 / 遗留

- 方案 A 未实施；未来如需受限管道须另立作业单。
- 组合命令的审批/升级仍由 `operator._validate_shell_command` 与 `policy.py` 硬拦截，
  本次未改安全边界。
- `t-22`（`test_front_i18n` pi 未使用键）由 pi-sessions 任务处理，不在本文件范围。
