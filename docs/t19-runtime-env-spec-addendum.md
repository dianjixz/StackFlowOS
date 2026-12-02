# t-19 补充规范：接口签名与实现口径（回应 review/t-19-review.md 打回）

本轮只做规范补全（不改代码）。目标是让 t-20 的执行方可以照签名直接落地，并用下方验收命令自证。

## E1 读文件分页（fs.read / project.read 同一套语义）

现状（真实工具 schema）：`fs.read(path, max_bytes)`；`max_bytes` 实际被实现限制在约 4000 字符处硬截断，末尾固定输出
`[结果已截断；需要细节就再查一次并缩小范围]`，无 offset、无总长、无已读范围。

目标入参：

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| path | str | 必填 | workspace 内相对路径，绝对路径需先经 attach 校验 |
| offset | int | 0 | 字节偏移（按 UTF-8 字节计，切分点对齐到字节边界） |
| limit | int | 16384 | 本次最多返回字节数，上限 65536 |
| max_bytes | int | — | 兼容别名，等价于 limit（保留旧调用） |

目标返回：

```json
{"ok": true, "data": {
  "path": "webui/src/screens/pi/usePiSession.ts",
  "total_bytes": 8483,
  "offset": 0,
  "next_offset": 16384,
  "truncated": false,
  "text": "..."
}}
```

语义约束：
- `total_bytes` 必填；`truncated` = `next_offset < total_bytes`；不再输出那句无信息的截断提示。
- `offset >= total_bytes` 时返回 `text=""`、`next_offset=null`、`truncated=false`，不报错。
- 若 `offset` 落在多字节字符中间，向后对齐到下一个字符边界并回填实际使用的 offset。
- 降级：实现未上线前，`max_bytes` 必须被完整尊重（不得再硬截断到 4000 字符），并返回 `total_bytes`/`truncated`。

验收：一次调用读出 8~16KB 文件全文（`total_bytes == len(text.encode())` 区间覆盖），8483 字节的 usePiSession.ts 用
`limit=16384` 单次读完，`truncated=false`。

## E2 单轮步数上限与断点续跑

配置项（config.py，均可被项目级 config 覆盖）：

```
operator.max_tool_steps      = 12   # 单轮工具调用上限，默认从 6~7 提到 12，可配置
operator.step_checkpoint     = true # 达上限时落盘断点
operator.checkpoint_dir      = ".stackflow/checkpoints"
```

断点结构（`checkpoint_dir/<session_id>.json`）：

```json
{"session_id": "...", "created_at": 1796200000000, "steps_used": 12, "max_tool_steps": 12,
 "executed": [{"step": 1, "tool": "fs.read", "args_digest": "sha256:...", "ok": true}],
 "pending": [{"tool": "fs.write", "args": {"path": "...", "content": "..."}}],
 "findings": ["..."], "resume_hint": "从 pending[0] 继续"}
```

续跑：用户输入「继续」/`continue` 时，运行时读 checkpoint，跳过 `executed` 已完成步骤，从 `pending[0]` 恢复，并把
`steps_used` 重置为 0（累计值另存 `steps_total`）。无 checkpoint 时按新任务处理，不静默重放。

验收：单轮可调度 ≥12 步；手动构造 `steps_used == max_tool_steps` 的场景后能看到 checkpoint 文件，且「继续」后从断点续跑。

## E3 受限 shell 通道（operator.exec）

工具名：`operator.exec`，schema `{command: str, cwd: str, timeout_s: int(默认 120)}`。

白名单来源：`rule.list` 中 `shell.exec` 规则的白名单（python3 / pytest / ls / cat / grep / git / find / wc / head / tail），
外加两条硬约束：
1. `cwd` 必须位于 attach 的项目根目录前缀内（`os.path.realpath` 后做前缀比较，拒绝 `..` 逃逸与符号链接逃逸）；
2. 命中危险模式（`rm -rf`、`sudo`、`curl|wget`、`> /`、`git push`、`chmod 777`）直接拒绝，不进审批。

审批：只读命令族（ls/cat/grep/find/wc/head/tail/git status|diff|log）自动放行；写类命令（python3 跑脚本、pytest、git 写操作）
走既有 approval 流程；attached-ro 项目一律拒绝（与 docs/self-hosting.md 一致）。

审计日志：`logs/operator/YYYY-MM-DD.log`，每行一条 JSON（append-only）：

```json
{"ts": 1796200000000, "agent_id": "operator", "tool": "operator.exec", "cwd": "/home/nihao/work/workspace/StackFlowOS",
 "command": "python3 -m pytest -q", "exit_code": 0, "duration_ms": 31200, "stdout_bytes": 812, "stderr_bytes": 0,
 "approval": "auto|approved|denied", "stdout_tail": "..."}
```

验收：执行 `ls` 与 `python3 -m py_compile <file>` 成功且当日日志有对应两行；执行 `rm -rf /tmp/x` 被拒绝且日志 `approval=denied`。

## E4 上下文用量（与 t-16 同源）

`/api/state`（及系统助手状态卡）新增：

```json
{"context": {"prompt_tokens": 12345, "completion_tokens": 678, "total_tokens": 13023,
             "budget_tokens": 200000, "source": "provider"}}
```

- provider 不返回 usage 时，`source="unavailable"`，数值字段一律 `null`，UI 显示「未提供」，**不得用估算值冒充真实 token**。
- 状态卡文案规则：有真实值 → `上下文 13,023 / 200,000 (6.5%)`；无真实值 → `上下文：未提供`。

验收：一次带 usage 的真实调用后状态卡显示真实数字；关闭 provider usage 后显示「未提供」而非 0 或估算。

## 交付状态（如实）

- 本文件为规范补全，未修改任何运行时代码，因此没有 `py_compile` 目标；未执行任何测试，不声称测试通过。
- 实际代码落地仍归 t-20（agent-coder-5，需 shell 通道）。t-19 的验收口径以本文 §E1–§E4 为准。
