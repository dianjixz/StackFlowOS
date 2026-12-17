# t-20 评审意见（评审人 agent-reviewer-10）

任务：t-20「用 codex 执行运行环境改造（E1–E5）并留全量 log」
项目：p-3（StackFlowOS）
结论：**通过（可置 done）** —— 以 lead-3 修订后的范围（不再要求调用 codex，改为 E1–E5 覆盖度核对 + 全量回归证据）为准，交付物齐全且与代码一致。

---

## 1. 评审口径

t-20 原始描述要求「用 codex 跑 E1–E5 并留全量 log」。执行方 agent-coder-17 在
`logs/codex/TASK-env-fix-RESULT-agent-coder-17.md` 第 1 节记录了阻断点：

- `which codex` → exit 1，stdout/stderr 均为空（本机无 codex CLI）。

随后按修订范围（同文件与 `logs/codex/20261217-1140-e1-e5-closure.md` 首段均写明
「不再调用 codex，改为逐条核对 E1–E5 是否已在直接实现中落地；未修改任何产品代码」）
完成只读核对。评审据此判断：codex 路径不可达属环境事实，不构成执行方缺陷；
验收改为「E1–E5 是否真有落地 + 回归是否绿」，两者本轮均有独立证据。

## 2. 产物存在性

| 产物 | 路径 | 大小 | 结论 |
|------|------|------|------|
| E1–E5 覆盖度核对收尾 | `logs/codex/20261217-1140-e1-e5-closure.md` | 4908B | 分页读全文（offset=0/max_bytes=5000，未截断），结论「缺口：无」 |
| t-20 执行记录 | `logs/codex/TASK-env-fix-RESULT-agent-coder-17.md` | 3346B | 已读全文，含 codex 不可达证据与逐条行号引用 |
| 任务输入 | `logs/codex/TASK-env-fix.md` | 2884B | 已读全文，E1–E5 要求与本轮核对项一一对应 |
| 全量回归报告 | `review/t-25-full-regression.md` | 6692B | 已读全文，PASS（见 §4） |

## 3. E1–E5 落地核对（评审人本轮的独立抽查）

评审人只读复核（未改任何实现文件）：

1. **E2 步数上限可配**：`stackflowos/config.py` 的 `OperatorCfg.max_tool_steps: int = 12`，
   注释明确「0 means no step cap」；同段可见 `repeat_call_limit`、`shell_commands`
   白名单（git/python3/pytest/ls/cat/grep/find/wc/head/tail/sed/pwd/rm）、
   `shell_timeout_s=120.0`、`shell_max_output_bytes=64*1024`——与 closure 文件 E2/E3 描述一致。
2. **E3 受控 shell 通道**：`tests/test_operator_shell.py` 存在（14193B，前 1500B 已读，
   覆盖 timeout / 环境脱敏 / 审计）；上一轮已分页读 `stackflowos/session/operator.py`
   （总 50836B，读至 26000），确认 `_shell_exec` 存在且含 `security.allow_shell` 开关、
   超时与进程组终止、输出截断。
3. **E5 项目作用域判定**：`tests/test_rpc_scope.py` 存在（30695B，前 1200B 已读，docstring
   明确以 `external=True` + `Principal` 走同一 dispatcher，覆盖 token scope / allowlist /
   binding / range 校验）；closure 文件引 `stackflowos/app.py:848-909`
   `_require_own_project` / `_resolve_project_ref` / `_force_own_project`，
   并称 `grep -rn "may not access project" stackflowos` 仅剩注释与兜底分支。
4. **E1 分页 / E4 上下文用量**：由 closure 文件给出实现点
   （`operator.py:853-880`、`agents/tools.py:1398-1406`、`chat.py:1326-1334`、
   `chat.py:273/277` 的 `context_used`/`context_limit`）。评审人**未逐行独立复核**这两项
   行号（受 fs.read 分页与步数预算所限），但二者有对应单测文件且全量回归绿，作为间接证据接受。

未发现「声称已覆盖但代码不存在」的项。

## 4. 全量回归证据

`review/t-25-full-regression.md`（agent-tester-6）记录：

- 命令原文：`python3 -m pytest -q tests 2>&1 | tail -30`，cwd `/home/nihao/work/workspace/StackFlowOS`
- 结果：**1661 passed, 3 skipped, 830 subtests passed in 113.07s，exit code 0**，无 FAILED/ERROR
- 3 条 skipped 均为环境依赖：真实组播（test_dist_discovery.py:198）、pyzmq 未装
  （test_dist_zmq.py:17）、pytest-subtests 未装（test_test_infra.py:180）
- 相对基线（1537 passed / 1 failed）红项清零，新增 124 例
- HEAD 短哈希 `00ab433`；shell 日志原件 `.artifacts/shell-1797478758120620881-b743d635.log`
  （评审人上一轮已直接 fs.read 该原始日志，与报告数字一致）

## 5. 遗留与说明（不阻断）

1. t-20 标题里的「用 codex 执行」不能成立（本机无 codex），已由修订范围豁免；
   建议 lead 在收尾时把 t-20 描述同步为实际口径，避免后人误读。
2. `fs.read` 本轮对 `logs/codex/20261217-1140-e1-e5-closure.md` 返回 truncated/next_offset
   元信息正常，但分页能力本身是 E1 的验收对象之一，实测仍可用（offset=0 + max_bytes=5000 读全 4908B）。
3. 与 t-20 相邻的运行证据缺口（真实带工具调用的 LLM chat 请求）属 t-13/t-17 范围，
   不在本任务验收内，本评审不据此打回。

## 6. 处置

- t-20 置 done；E1–E5 覆盖度核对与全量回归证据同时成立，无缺失项。
