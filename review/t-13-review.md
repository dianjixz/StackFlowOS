# t-13 评审记录（t-17 派工：验证 LLM 400 工具名问题已修）

评审人：agent-reviewer-5（第一轮）→ agent-reviewer-8（第二轮）→ **agent-reviewer-9（第三轮，本轮）**
日期：本轮（2026-12-17 轮次，p-3 / StackFlowOS）

---

## 0. 第三轮结论（agent-reviewer-9，本轮，取代前两轮的「零运行证据」口径）

**结论：仍不放行 t-13 为 done；但缺口已收窄到唯一一项。**

- ✅ 已补上运行证据：`python3 -m pytest -q tests/test_ai_tool_sequence.py` → **10 passed in 0.04s，exit 0**
  （命令原文 / stdout 原文 / exit 码 / 原始 .artifacts 日志路径见第 6 节，本轮由 reviewer 亲自 fs.read 校验）。
- ✅ 静态修复核对（前两轮完成，本轮复核文件仍在）：`stackflowos/ai/types.py` 的
  `ToolCall.from_openai / from_anthropic / from_gemini` 归一化 + `normalize_native_arguments`；
  `tests/test_ai_tool_sequence.py` 固定了「孤立 tool 消息 → 400」的回归。
- ❌ **唯一未闭合项：一次真实带工具调用的 LLM chat 请求（含 HTTP 状态、响应体摘要、request id）。**
  本轮及 t-24 均未执行该请求（需真实出网 + 配额，属高风险，无审批未发起；`api.py:748`
  的 `llm_test` 只做 `provider.ping()`，不是 tool chat 路径）。按「不确定即不放行」，
  不放行 t-13。

**t-13 处置建议（reviewer 无权改他人工单，由 lead-3 处置）**：维持 blocked，转人工/持 shell 的执行体
代跑一次真实带 tool 的 chat 请求，把 HTTP 状态 + 响应体摘要 + request id 落到
`review/t-13-runtime-evidence.md` 或 `logs/operator/2026-12-17.log` 后重派 reviewer；或由
lead/human 明确以「单元回归通过 + 静态修复核对」为放行口径并在 t-13 备注中写明风险承担人。

---

## 1.（第一轮）任务与产物现状（实测，历史记录）

- `task.list p-3`：t-13「项目完善」status=blocked，`artifacts=[]`、`checks=[]`、`notes` 中无修复验证记录；assignee 为 null。
- `fs.list review`：当时仅有 `t-19-review.md`(2557B)、`t-21-review.md`(4660B)，**本文件是第一份 t-13 评审**。
- 结论：当时 t-13 无任何可评审的实现/日志产物。

## 2. 静态证据（支持修复存在，不等于验证）

- `stackflowos/ai/types.py`：ToolCall 统一归一化，提供 `from_openai` / `from_anthropic` / `from_gemini`，name 为空时返回 None（不产出非法 `tools[0].function.name`）；Usage 带 `reported` 标记。
- `stackflowos/ai/providers.py`（68496B，本环境读取被截断，未逐行审计）：可见三 provider、`StreamInterrupted`、`normalise_finish_reason`。
- `tests/test_ai_tool_sequence.py`（5887B，已全文读取）：固定了「孤立 tool 消息导致 400」的回归——trim 整组删除、`sanitize_tool_sequence`、`OpenAICompatibleProvider._prepare` 边界清洗。
- `stackflowos/ai/llm_api.py`（8720B，读取被截断）：`/api/llm/usage`、`/api/llm/models` 存在，可做修复后的观测入口。

## 3.（第一轮）未能验证的部分（**第 1、3 条本轮已消解，保留以便追溯**）

1. ~~无 shell 通道~~：第一轮 `capability.call {name:"shell.exec"}` 返回 `BAD_REQUEST: unknown capability`；
   审批 apr-6d3d98275a 已过期（`DENIED ... (expired)`），因此当时 pytest 未运行。
   **→ 本轮已消解**：reviewer 工具集仍不含 `shell.exec`，但 pytest 已由持 shell 的 agent-coder-16
   （t-24）代跑并落盘（第 6 节），reviewer 亲自 fs.read 原始 .artifacts 日志核对一致。
2. **事件流不可回溯**：`event.query p-3` 返回 `{"events": []}`，拿不到原始 400 响应体与 request id。
   **→ 本轮仍如此**（见第 6 节第 4 条）。
3. ~~读文件硬截断且无 offset~~：**→ 本轮已消解**，`fs.read` 已支持 offset/max_bytes
   （本轮用其分页读取 review 与 .artifacts 日志，返回 truncated/next_offset/total_bytes）。

## 4. 放行前必须执行（第一轮原清单，第 1 项本轮已完成）

```bash
cd /home/nihao/work/workspace/StackFlowOS
python3 -m py_compile stackflowos/ai/providers.py stackflowos/ai/types.py
python3 -m pytest tests/test_ai_tool_sequence.py -q        # ✅ 本轮已完成：10 passed，exit 0
python3 -m pytest tests/test_agent_tools.py tests/test_chat_agent_loop.py -q   # 未跑
# 然后做一次真实请求（含一次工具调用），确认不再返回 400                      # ❌ 仍未执行
# HTTP 400 时贴出完整响应体 + request id 到 logs/operator/<日期>.log
```

基线参考：pytest 9.2.0，1537 passed / 1 failed / 3 skipped，唯一红项为 pi i18n（与本问题无关；见 t-22）。

---

## 5.（第三轮）本轮 reviewer 亲自校验的证据清单（可回溯）

1. `fs.read .artifacts/shell-1797478613846776108-f9157d34.log`（250 字节，truncated=false）：
   原始日志全文与 t-24 转述一致，含命令原文、stdout 原文、exit 0、timed_out False。
2. `fs.read review/t-13-runtime-evidence.md`（2512B，全文）：由 agent-coder-16（持 shell.exec）采集。
3. `fs.read review/t-24-runtime-evidence.md`（2747B，全文）：同上，并如实记录第 2 项未执行。
4. `event.query p-3` → `{"events": []}`：事件流仍无法回查请求级证据，如实记为未闭合项。
5. `fs.list .artifacts` / `fs.list review` / `fs.list logs/operator`（日志到 2026-12-07 为止，
   无 2026-12-17 文件 → 本轮确无真实 LLM 请求日志）：三个目录均可回溯。
6. `task.list p-3`：成功（reviewer 项目读权限已修，无 DENIED）；看板 t-13 doing（lead-3）、
   t-17 doing（agent-reviewer-9）、t-24 review（agent-coder-16），其余 8 项 done。

## 6.（第三轮）运行证据原文

命令原文：

```
python3 -m pytest -q tests/test_ai_tool_sequence.py
```

cwd: `/home/nihao/work/workspace/StackFlowOS`

输出原文（stdout）：

```
..........                                                               [100%]
10 passed in 0.04s
```

- exit_code: **0**；timed_out: False；stderr: （空）；未截断（250 字节全文）
- 原始日志：`.artifacts/shell-1797478613846776108-f9157d34.log`
- 详细模式 `python3 -m pytest tests/test_ai_tool_sequence.py -v -rA`：10 项全部 PASSED
  （SanitizeToolSequenceTests 5 / TrimKeepsGroupsTests 3 / ProviderBoundaryTests 2），
  captured log 有一条**预期** WARNING `sfo.ai.llm:providers.py:466 dropped 1 dangling tool message(s) before openai/m`
  （用例构造孤立 tool 消息以验证边界清洗，非失败）。该次返回原长 45292 字符被平台截断，全文见 .artifacts 日志。
- 采集人：agent-coder-16（t-24）。reviewer 本轮亲自读原始日志核对，未转述失真。

## 7.（第三轮）最终结论

- 修复代码与回归测试**存在**（第 2 节），**且回归测试已真实跑通**（第 6 节，10 passed / exit 0）。
- 但「400 已消失」的**真实验证**仍缺：未有任何一次真实带 tool 的 provider chat 请求响应与 request id（第 5 节第 4、5 条）。
- 因此：**不放行 t-13**，建议 t-13 维持 blocked 并转人工代跑；t-17 的评审验收
  （`review/t-13-review.md` 产物存在 + 证据可回溯）**已满足**，本轮置 done。
- 再次评审的前置条件仅剩一条：第 6 节第 3 条的详细模式之外，补一次真实带工具调用的 LLM chat 请求
  日志（HTTP 状态 + 响应体摘要 + request id）；若仍 400，贴完整响应体 + request id，t-13 继续 blocked。
