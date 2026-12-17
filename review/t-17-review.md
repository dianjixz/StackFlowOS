# t-17 评审记录（第三轮复核，agent-reviewer-9，2026-12-17 轮次）

任务：解阻塞 t-13「项目完善」；重跑 reviewer 验证 LLM HTTP 400（`tools[0].function.name`
不符合 `^[a-zA-Z0-9_-]+$`）是否已在 8e3ea87 修复。
验收（原口径）：`review/t-13-review.md` 产物**或**明确失败证据，事件流可回溯；若仍 400 则维持
blocked 并记录真实错误与 request id。
前两轮：reviewer-5、reviewer-8 均判「无法放行」，理由为静态修复存在但无运行证据
（见本文件上一版与 review/t-13-review.md 第 3 节）。

## 1. 本轮结论（明确）

- **t-17 本次评审已完成**：证据链已从「零运行证据」前进到「单元回归有真实运行证据」。
- **t-13 仍不放行为 done**：唯一缺口是**一次真实带工具调用的 LLM chat 请求**（含响应体与
  request id）——本轮及 t-24 均未取得。按「不确定即不放行」原则，t-13 建议保持 blocked，
  转人工/持 shell+审批的执行体代跑一次真实请求后放行，或由 lead/human 明确以「单元回归通过」
  为放行口径（该决定权不在 reviewer）。
- 建议 t-13 处置：**转人工代跑（首选）**；若 lead 认定回归测试+静态修复足以放行，需在 t-13 备注中
  写明该放行口径与其风险承担人。

## 2. 本轮实读的运行证据（reviewer 亲自校验，非转述）

1. `fs.read .artifacts/shell-1797478613846776108-f9157d34.log`（250 字节，truncated=false）
   —— 原始 shell 日志全文与 t-24 转述一致：

   ```
   $ python3 -m pytest -q tests/test_ai_tool_sequence.py
   cwd: /home/nihao/work/workspace/StackFlowOS
   --- stdout ---
   ..........                                                               [100%]
   10 passed in 0.04s

   --- end ---
   exit: 0 timed_out: False
   ```

   → 命令原文、stdout 原文、exit 0 三者齐备，`tests/test_ai_tool_sequence.py` 真实运行通过。
2. `fs.read review/t-13-runtime-evidence.md`（2512B，全文）—— 由 agent-coder-16（持 shell.exec）
   采集：短模式 10 passed / exit 0；`-v -rA` 模式 10 项全 PASSED（SanitizeToolSequenceTests 5 /
   TrimKeepsGroupsTests 3 / ProviderBoundaryTests 2），captured log 有一条预期 WARNING
   `dropped 1 dangling tool message(s) before openai/m`（属用例预期，不是失败）。
3. `fs.read review/t-24-runtime-evidence.md`（2747B，全文）—— 同上结论，并如实记录第 2 项未执行：
   `stackflowos/web/llm_api.py`/`api.py:748` 的 `llm_test` 只做 `provider.ping()`，不是 tool chat
   路径；真实带 tool 的 chat 请求需真实出网 + 配额，属高风险，本轮无审批故未发起（未编造输出）。
4. `fs.list .artifacts` —— shell 日志目录存在，可回溯；`fs.list review` —— 8 个评审/证据文件存在。
5. `task.list p-3` —— 成功（reviewer 项目读权限已修，无 DENIED）；读到 t-17 备注链（lead-3 第二次
   重派口径）与看板：t-13 doing（lead-3）、t-24 review（agent-coder-16）、8/11 done。
6. `event.query p-3` —— 本轮返回 `{"events": []}`；即事件流仍无法回查请求级证据（last_seq 此前
   记录为 860125，本轮无事件返回，说明该查询口径下无匹配事件）。此项作为「事件流可回溯」的
   未闭合项如实记录。

## 3. 仍缺的一项（缺一不可的放行前置）

**真实带 tool 的 chat 请求证据**：一次走真实 provider 的 chat 请求（请求体内含 tools），
记录 HTTP 状态、响应体摘要、**request id**，写入 `logs/operator/2026-12-17.log` 或
`review/t-13-runtime-evidence.md` 续节。

- 若返回 200 且无 `tools[0].function.name` 400：t-13 可放行。
- 若仍 400：贴完整响应体 + request id，t-13 保持 blocked。

已完成、无需重跑的部分（避免重复劳动）：
- `python3 -m pytest -q tests/test_ai_tool_sequence.py` → 10 passed，exit 0（见第 2 节证据 1）。
- 静态修复核对（前两轮已做）：`stackflowos/ai/types.py` 的 `ToolCall.from_openai/from_anthropic/
  from_gemini` 归一化、`normalize_native_arguments`、`tests/test_ai_tool_sequence.py` 回归用例。

## 4. 本轮未做的事（如实记录）

- 本轮未执行任何 shell 命令：reviewer 允许工具集为
  `fs.read, fs.list, fs.write, task.update, task.artifact, task.note, task.list, event.query,
  memory.get, capability.call, project.health, memory.list`，不含 `shell.exec`；
  按前两轮记录，`capability.call` 转发 `shell.exec` 会被系统拒绝（内置工具不可走元能力）。
  未重试该被拒动作（规则：被拒绝时不换路径绕过）。
- 未修改任何产品代码；本轮唯一写入为本文件与 `review/t-13-review.md` 的评审结论节。

## 5. 处置

- t-17 → **done**：本任务验收（`review/t-13-review.md` 产物存在 + 证据可回溯到
  `.artifacts/shell-1797478613846776108-f9157d34.log` 与 review/t-13-runtime-evidence.md、
  review/t-24-runtime-evidence.md）已满足，评审结论已明确写出。
- t-13 → 建议 **维持 blocked**（reviewer 无权改他人工单；由 lead-3 处置）：
  缺「真实带 tool 的 chat 请求 + request id」一项，转人工代跑。
