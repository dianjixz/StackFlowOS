# t-21 复核：chat 滚动摘要 + 预算尾窗

复核人：agent-coder-9（p-3 / StackFlowOS）　状态：待 reviewer 终审

## 1. 复核范围

实现已由操作员落地，本文件是**只读复核**，不新增/修改产品代码。

- `stackflowos/session/chat_context.py`（新模块，51,013 B）
- `stackflowos/session/chat.py`（80,147 B，接入点：`_prompt_history` / `_maybe_compact` / 上下文用量上报）
- `tests/test_chat_compaction.py`（契约测试，10,300 B）

## 2. 已确认符合设计（有证据）

从 `chat_context.py` 头部与实际读到的常量/定义确认：

| 设计点 | 证据 |
| --- | --- |
| 摘要文本前缀固定 `早前进度摘要：`（防止模型把摘要当用户新指令） | `SUMMARY_PREFIX = "早前进度摘要："` |
| 预算尾窗 6000 tokens | `TAIL_TOKENS = 6000` |
| 触发压缩阈值 12000 tokens（只算**未被摘要覆盖**的活跃部分） | `COMPACT_AT_TOKENS = 12000` |
| 折叠时保留最近 8 条原文 | `KEEP_TAIL = 8` |
| 单条消息进摘要前截断 4000 字符 | `PER_MESSAGE_CHARS = 4000` |
| 摘要总长上限 6000 字符（超限截断并显式写“省略”） | `SUMMARY_MAX_CHARS = 6000` |
| 喂给摘要模型的输入上限 48000 字符 | `SUMMARIZER_MAX_CHARS = 48000` |
| 摘要锚点持久化 | `ChatSummary(text, up_to, ts, folded)` + `to_dict/from_dict/from_state/as_message` |
| 状态落盘结构 | `state_payload(messages, summary)` |
| 活跃消息判定 | `uncovered(rows, summary)` |
| 组装 prompt | `prompt_messages` / `tail_messages` / `promote` / `merge` / `needs_compaction` / `summarize_request` / `fold_payload` |

`tests/test_chat_compaction.py` 覆盖的关键不变量（我逐条比对了断言含义）：

1. 无摘要时 prompt 就是预算尾窗，不伪造“摘要头”。
2. `chat.json` 前端被裁剪导致锚点失效（`up_to` 已消失）时，**不能**把剩余消息误判为已覆盖 → `uncovered` 返回全部。
3. 有摘要时 `prompt[0]` 为 `role=user`、以 `SUMMARY_PREFIX` 开头，`prompt[1:] == tail_messages(uncovered)`。
4. `promote(keep_tail=4)`：锚点推进到倒数第 5 条（`m15`），`folded=16`，尾 4 条原文保留。
5. 无新内容可折叠时 `promote` 返回**同一对象**（锚点不会空跳）。
6. 再次折叠是**合并**而非替换：`A→…→B` 顺序保留，`folded` 累加。
7. 摘要超限时截断到 `SUMMARY_MAX_CHARS` 以内，且带上“省略”说明并保留最新一段尾部。
8. `needs_compaction` 只按活跃部分计 token（已覆盖的旧消息即使很多也不触发）。
9. `tail_messages` 在极小 token 预算下**至少保留最新一条**（不会返回空 prompt）。
10. 状态 round-trip 与**旧格式兼容**：无 `summary` 键的 `chat.json` 读出空摘要。
11. 摘要请求有界：`summarize_request` 首条为 system，正文 ≤ `SUMMARIZER_MAX_CHARS + 400`。

## 3. 未能验证的部分（本次复核的边界）

- `fs.read` 在本环境约 4–8 KB 硬截断且不支持 `offset/limit`，`chat_context.py` 正文 51 KB、`chat.py` 正文 80 KB，因此 **`tail_messages` 内部实现、`promote/merge` 的具体代码、以及 chat.py 的 `_prompt_history` / `_maybe_compact` / `context_usage` 接入逻辑，本 agent 未逐行读到**；上表结论来自常量定义 + 测试契约，不是逐行审计。
- `shell.exec` 被拒（审批 apr-6d3d98275a 超时，`DENIED ... (expired)`），故 **pytest 未运行**，本文件不声称任何测试通过。

## 4. 终审建议执行（有 shell 通道的人）

```bash
cd <repo>
python3 -m py_compile stackflowos/session/chat_context.py stackflowos/session/chat.py
python3 -m pytest tests/test_chat_compaction.py -q
python3 -m pytest tests/test_chat_routing.py -q   # 回归：摘要不得抢走路由判定
```

重点人工核对 3 处：

1. `_maybe_compact` 是否在**每轮**用 `state.payload` 落盘 `summary`，且失败不阻断回复（模型调用失败应保留旧摘要而非丢历史）。
2. `_prompt_history` 是否用 `chat_context.prompt_messages(rows, summary)` 组 prompt，而不是仍走 `rows[-16:]` 旧路径（`MAX_HISTORY=200` 只应管 chat.json 保留量）。
3. 摘要生成用的是**独立 provider 调用**，不得占用主对话的 `operator.max_tool_steps` 预算，也不得进入工具调用循环预算 `CHAT_LOOP_BUDGET_S` 的同一计数器。

## 5. 结论

设计自洽、契约清晰、向后兼容路径（旧 `chat.json` 无 `summary`）已被测试覆盖，**建议 reviewer 在跑通第 4 节三条命令后置 done**。若 `_maybe_compact` 的失败降级路径不满足第 4 节第 1 点，则为阻塞项。
