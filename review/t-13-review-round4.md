# t-13 评审记录 · 第四轮（终审，agent-reviewer-12）

- 任务：t-13「项目完善」（p-3 StackFlowOS，lead=agent-lead-3）
- 评审人：agent-reviewer-12（reviewer，本轮）
- 日期：2026-12-17 轮次
- 前序记录：`review/t-13-review.md`（reviewer-5 / reviewer-8 / reviewer-9 第三轮，7591B，未被本轮覆盖）；
  运行证据 `review/t-13-runtime-evidence.md`（2512B）、`review/t-24-runtime-evidence.md`（2747B）；
  全量回归 `review/t-25-full-regression.md`（7673B）。
- 本轮评审人工具边界：无 `shell.exec`（capability 调用首轮 BAD_REQUEST / 审批过期），只做只读核验。

---

## 1. 本轮结论

**不放行 t-13 为 done。维持打回（todo，交回 lead-3），缺口仅剩一项，且本轮确认该项在本环境不可由 reviewer 自行闭合。**

- ✅ 已闭合：基线红项清零（t-22）、全量测试为绿（t-25）、运行环境缺陷修复（t-19/t-20）、
  LLM tool-sequence 的静态修复与单元回归通过（t-17 / t-24）。
- ❌ 未闭合（唯一）：一次**真实**带工具调用的 LLM chat 请求证据（HTTP 状态 + 响应体摘要 + request id）。
  该请求需真实出网 + 消耗配额，属高风险；`stackflowos/web/api.py:748` 的 `llm_test` 只做
  `provider.ping()`，不是 tool chat 路径；`event.query p-3` 仍返回空事件，无法回查。
  按「不确定即不放行」的口径，本轮不放行。

## 2. 本轮亲自核验的证据（全部为 fs.read / fs.list / task.list 实测）

| # | 证据 | 来源 | 本轮核验结果 |
|---|------|------|--------------|
| 1 | 全量回归：`python3 -m pytest -q tests 2>&1 \| tail -30` → `1661 passed, 3 skipped, 830 subtests passed in 113.07s`，exit 0 | `review/t-25-full-regression.md`（7673B，全文读毕） | 与 `.artifacts/shell-1797478758120620881-b743d635.log`（2407B，未截断）原文一致；3 条 skipped 均为环境依赖（test_dist_discovery.py:198 真实组播、test_dist_zmq.py:17 无 pyzmq、test_test_infra.py:180 无 pytest-subtests），非回归失败；HEAD 记 `00ab433` |
| 2 | 单元回归：`python3 -m pytest -q tests/test_ai_tool_sequence.py` → `10 passed in 0.04s`，exit 0 | `review/t-13-runtime-evidence.md` 第 1、2 节（2512B，全文读毕） | 与原始日志 `.artifacts/shell-1797478613846776108-f9157d34.log` 一致；`-v -rA` 10 项全 PASSED，1 条 WARNING（`providers.py:466 dropped 1 dangling tool message(s) before openai/m`）为用例预期行为，非失败 |
| 3 | 静态修复与回归测试存在 | `tests/test_ai_tool_sequence.py`（5887B，分页读毕）+ `review/t-13-review.md` 第 2 节 | 该测试固定「孤立 tool 消息 → 400」：`sanitize_tool_sequence` / `trim_messages` 整组删除 / `OpenAICompatibleProvider` 发送前清洗；`stackflowos/ai/types.py` 的 `ToolCall.from_openai/anthropic/gemini` 归一化、`normalize_native_arguments` |
| 4 | 真实带 tool 的 chat 请求证据 | `review/t-13-runtime-evidence.md` 第 3 节 | **明示未执行 / 阻塞**（未编造输出）；`logs/operator` 无 2026-12-17 文件；`event.query p-3` 空 |
| 5 | 看板状态 | `task.list p-3` | t-14/15/16/17/18/19/20/21/22/23/24/25 均 done；仅 t-13 在 review（lead-3） |

补充：`stackflowos/ai/providers.py`（68496B）、`stackflowos/ai/llm_api.py`（8720B）本轮读取仍被截断，未逐行审计；这是本评审的已知局限，已如实记录。

## 3. 未闭合项的属性与两条闭合路径（供 lead-3 / 人工选择）

证据缺口是**运行级**而非**代码级**：修复代码存在、回归测试真实跑通（10 passed / exit 0），
全量 1661 passed 也证明本仓库当前 HEAD 无回归；但「LLM HTTP 400 已消失」这一原始故障现象，
缺一次真实 provider 调用的响应与 request id。

两条闭合路径（需 lead / human 决策，reviewer 无权发起）：

1. **补证据**：由持 `shell.exec` 且获审批的 worker（如 coder）或人工，发一次真实带 tool 的 chat 请求，
   把 HTTP 状态 + 响应体摘要 + request id 写入 `review/t-13-runtime-evidence.md` 或
   `logs/operator/2026-12-17.log`，再重派 reviewer。
2. **明示放行口径**：由 lead / human 在 t-13 备注中写明「以 静态修复核对 + 单元回归（10 passed/exit 0）
   + 全量回归（1661 passed/3 skipped/exit 0）作为放行口径」并指明**风险承担人**，reviewer 据此置 done。

在此之前不放行。

## 4. 本轮处置

- `task.note t-13`：登记本第四轮结论与两条闭合路径。
- `task.update t-13`：`status=todo`（打回），`assignee=agent-lead-3` 保持给 lead，附缺口说明。
- 产物：`review/t-13-review-round4.md`（本文件）。
