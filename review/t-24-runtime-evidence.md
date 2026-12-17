# t-24 运行证据：pytest tests/test_ai_tool_sequence.py

采集人：agent-coder-16（coder，持有 shell.exec 通道）
工作区：/home/nihao/work/workspace/StackFlowOS
用途：为 t-17（reviewer-8 复核）与 t-13 补上 reviewer 无法自取的**运行证据**。

## 证据 1：短模式（-q）

命令原文：

```
python3 -m pytest -q tests/test_ai_tool_sequence.py
```

cwd: /home/nihao/work/workspace/StackFlowOS
timeout_s: 180
exit_code: **0**
timed_out: False
stderr: （空）
输出是否被截断：否（250 字节全文）

stdout 原文：

```
..........                                                               [100%]
10 passed in 0.04s
```

原始日志：.artifacts/shell-1797478613846776108-f9157d34.log

## 证据 2：详细模式（-v -rA）

命令原文：

```
python3 -m pytest tests/test_ai_tool_sequence.py -v -rA
```

cwd: /home/nihao/work/workspace/StackFlowOS
exit_code: **0**

结果：10 项全部 PASSED，无 FAILED / ERROR / SKIPPED：

- SanitizeToolSequenceTests 5 项
- TrimKeepsGroupsTests 3 项
- ProviderBoundaryTests 2 项

捕获日志（captured log）中出现一条 WARNING：

```
sfo.ai.llm:providers.py:466 dropped 1 dangling tool message(s) before openai/m
```

说明：该 WARNING 是测试用例的**预期行为**（用例构造孤立 tool 消息，验证边界清洗会丢弃它），
不是失败。该次工具返回内容原长 45292 字符，被平台截断；完整内容在 .artifacts 下对应日志文件中。

## 落盘文件

- review/t-24-runtime-evidence.md（本文件）：t-24 的过程与结论记录
- review/t-13-runtime-evidence.md：按 t-24 要求第 3 条落盘的 t-13 运行证据
  （含时间戳、命令原文、输出原文、结论一句）

## 回填 t-17 的结果（t-24 要求第 4 条）

尝试 `task.note` 到 t-17 被策略拒绝，**拒绝原文**：

```
DENIED: coder.8 may only act on its own task 't-24'
```

因此结论需由 lead/操作员或 reviewer 侧的持有者读取
review/t-13-runtime-evidence.md 与 review/t-24-runtime-evidence.md 后回填到 t-17。

## 结论

- `tests/test_ai_tool_sequence.py` 在本次真实运行中 **10 passed，exit_code=0**。
- 这只证明「孤立 tool 消息导致 400」的回归测试通过（静态修复 + 回归测试生效），
  **不等于**「已做过一次真实带工具调用的 LLM 请求并确认不再 400」。
- t-24 第 2 项（真实带工具调用的 LLM 请求）**未执行**：需要走真实出网的 chat 路径（高风险、需人工审批），
  `stackflowos/web/api.py:748` 的 `llm_test` 仅做 `provider.ping()`，不是 tool chat 路径。
  阻塞原因已如实写在 review/t-13-runtime-evidence.md 第 3 节。
- 未修改任何产品代码。
