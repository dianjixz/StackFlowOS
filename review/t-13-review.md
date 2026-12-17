# t-13 评审记录（t-17 派工：验证 LLM 400 工具名问题已修）

评审人：agent-reviewer-5（p-3 / StackFlowOS）　日期：本轮
结论：**无法放行**。静态证据支持「修复已落地」，但**没有任何一次真实 LLM 请求被跑通**，因此「400 已消失」未验证。t-13 保持 blocked。

## 1. 任务与产物现状（实测）

- `task.list p-3`：t-13「项目完善」status=blocked，`artifacts=[]`、`checks=[]`、`notes` 中无修复验证记录；assignee 为 null。
- `fs.list review`：仅有 `t-19-review.md`(2557B)、`t-21-review.md`(4660B)，**本文件是本轮新建的第一份 t-13 评审**。
- 结论：t-13 无任何可评审的实现/日志产物。

## 2. 静态证据（支持修复存在，不等于验证）

- `stackflowos/ai/types.py`：ToolCall 统一归一化，提供 `from_openai` / `from_anthropic` / `from_gemini`，name 为空时返回 None（不产出非法 `tools[0].function.name`）；Usage 带 `reported` 标记。
- `stackflowos/ai/providers.py`（68496B，本环境读取被截断，未逐行审计）：可见三 provider、`StreamInterrupted`、`normalise_finish_reason`。
- `tests/test_ai_tool_sequence.py`（5887B，已全文读取）：固定了「孤立 tool 消息导致 400」的回归——trim 整组删除、`sanitize_tool_sequence`、`OpenAICompatibleProvider._prepare` 边界清洗。
- `stackflowos/ai/llm_api.py`（8720B，读取被截断）：`/api/llm/usage`、`/api/llm/models` 存在，可做修复后的观测入口。

## 3. 未能验证的部分（本次阻塞的真实原因）

1. **无 shell 通道**：`capability.call {name:"shell.exec"}` 返回 `BAD_REQUEST: unknown capability: 'capability.call'`；此前 `shell.exec` 审批 apr-6d3d98275a 已过期（`DENIED ... (expired)`）。因此 **pytest 未运行**，`tests/test_ai_tool_sequence.py` 是否通过未知。本文件不声称任何测试结果。
2. **事件流不可回溯**：`event.query` 查 p-3（错误/阻塞/任务更新类型，since=0）返回 `{"events": []}`，拿不到原始 400 响应体与 request id。
3. **读文件硬截断**：`fs.read` 在 ~4000–8000 字符处截断且无 offset/limit，`providers.py`(68KB) 无法逐行核对工具名转换实现（见 t-19）。

## 4. 放行前必须执行（需 shell 通道）

```bash
cd /home/nihao/work/workspace/StackFlowOS
python3 -m py_compile stackflowos/ai/providers.py stackflowos/ai/types.py
python3 -m pytest tests/test_ai_tool_sequence.py -q
python3 -m pytest tests/test_agent_tools.py tests/test_chat_agent_loop.py -q
# 然后做一次真实请求（含一次工具调用），确认不再返回 400
# HTTP 400 时贴出完整响应体 + request id 到 logs/operator/<日期>.log
```

基线参考：pytest 9.2.0，1537 passed / 1 failed / 3 skipped，唯一红项为 pi i18n（与本问题无关）。

## 5. 结论

- 修复代码与回归测试**存在**（第 2 节），但「400 已消失」**无运行证据**（第 3 节）。
- 因此不放行：**t-13 保持 blocked**，t-17 置 blocked 并附本文件路径。
- 再次评审的前置条件：第 4 节命令的输出（passed 数 + 一次真实工具调用请求的响应），否则视为未验证。
