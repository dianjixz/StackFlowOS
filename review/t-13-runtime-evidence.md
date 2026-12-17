# t-13 运行证据（由 t-24 / agent-coder-16 采集）

时间戳：2026-12-17 轮次（本会话）
采集人：agent-coder-16（coder，持有 shell.exec 通道）
工作区：/home/nihao/work/workspace/StackFlowOS
用途：t-17 结论要求「把 `python3 -m pytest -q tests/test_ai_tool_sequence.py` 的命令原文 + 完整输出
（末尾含 passed/failed 行）写入 review/t-13-review.md」；reviewer 会话无 shell.exec，
故由 coder 代跑并把原文落盘于本文件。

## 1) 命令原文与输出原文（-q）

```
$ python3 -m pytest -q tests/test_ai_tool_sequence.py
cwd: /home/nihao/work/workspace/StackFlowOS
--- stdout ---
..........                                                               [100%]
10 passed in 0.04s

--- end ---
exit: 0 timed_out: False
```

- exit_code: 0
- stderr: （空）
- 输出未截断（250 字节全文）
- 原始日志：.artifacts/shell-1797478613846776108-f9157d34.log

## 2) 详细模式（-v -rA）

```
$ python3 -m pytest tests/test_ai_tool_sequence.py -v -rA
cwd: /home/nihao/work/workspace/StackFlowOS
```

- exit_code: 0
- 10 项全部 PASSED，无 FAILED / ERROR / SKIPPED：
  - SanitizeToolSequenceTests 5 项
  - TrimKeepsGroupsTests 3 项
  - ProviderBoundaryTests 2 项
- captured log 有一条 WARNING（属用例预期行为，非失败）：
  `sfo.ai.llm:providers.py:466 dropped 1 dangling tool message(s) before openai/m`
- 该次工具返回原长 45292 字符，被平台截断；完整输出见 .artifacts 下对应 shell 日志。

## 3) 真实带工具调用的 LLM 请求（t-24 第 2 项）

**未执行 / 阻塞。** 原因（如实记录，未编造输出）：

- 本次会话未对真实 provider 发起请求；`stackflowos/web/api.py` 里的观测入口是
  `llm_test`（`/api/llm/test` 路径族），实现为 `provider.ping()`（api.py:748-761），
  只回 `provider/model/ok/latency_ms/error`，**不是**带工具调用的 chat 请求路径。
- 需走真实带 tool 的 chat 路径（会真实出网 + 消耗配额，属高风险，需人工审批），
  本轮未取得审批准入，因此不发起，也不声称结果。
- 结论：t-17 放行条件第 2 条（真实 LLM 请求响应体 + request id）**仍未满足**。

## 4) 结论（一句）

`tests/test_ai_tool_sequence.py` 真实运行 10 passed / exit 0（可回溯至 .artifacts 日志），
证明材料化修复与回归测试生效；但尚未做真实带工具调用的 LLM 请求，t-13/t-17 的真实请求证据缺口未闭合。
