# pi agent 集成（pi）

> Phase 1：控制面。pi 作为**操作员自己的终端**跑在项目工作区里，每次工具执行写审计，
> 但**不走** `approval.0`。屏幕（Phase 2）与审批桥（Phase 3）见文末。
>
> 所有权：`stackflowos/pi_agent/**`、`tests/test_pi_agent.py`、本文档。
> 未修改 `app.py`、`web/api.py`、`l2/**`；只动了两个共享文件：
> `config.py` 新增 `pi` 配置段与 `dict[str, str]` 的解析分支，`extensions.py` 加一行注册。

## 1. 为什么是 RPC 模式

pi 1.7.0 提供 `--mode rpc`：长期存活子进程，stdin/stdout 上走严格 JSONL，
专门用于 IDE / 自定义 UI 集成（pi 文档 `docs/rpc.md` 原话）。因此集成不需要魔改 pi，
SFO 侧只需要一个进程管理器 + 事件投影 + 一个屏。

## 2. 进程模型

```
hub (Python)                                     pi 子进程 (Node)
  PiRuntime ── spawn ──────────────────────────▶ pi --mode rpc
   │  cwd        = 项目 workspace                  │
   │  --session-dir = <state>/pi/<project_id>      │
   │  --session  = 该目录下最新的 .jsonl（有则续接）│
   │  stdin/stdout = JSONL（按 LF 切，不用 readline）│
   │  stderr       = 诊断日志，绝不当协议解析         │
   └─ on_record(project_id, record) ──▶ EventLog
```

- **一个项目一个进程**，`acquire()` 惰性拉起；`max_processes` 满时淘汰最久未用的。
- **会话续接**：每次 spawn 都带上 `--session <会话目录里最新的 .jsonl>`。
  `--session-dir` 只决定**存到哪**，不负责续上——不带 `--session` 的新进程会开一个空会话，
  于是进程被回收/淘汰/崩溃/hub 重启后，屏幕看起来就是「刷新一下历史没了」。
  有了续接，进程表只是缓存，`.jsonl` 才是对话的真相源。
  最新的会话文件打不开时（被删、损坏、cwd 已变）记一条 warning 并以新会话兜底，
  不让一个坏文件把整个项目的屏幕顶死。
- **就绪判定**：spawn 后立刻发 `get_state` 当握手，超时即杀掉并报 `Unavailable`。
- **命令相关性**：`id` 由 runtime 生成，调用方传入的 `id` 会被丢弃。
- **超时**：`command_timeout_s`，超时抛 `Timeout`（HTTP 504）。
- **回压**：写 stdin 后 `await drain()`。
- **空闲回收**：`session_ttl_s`（0 = 不回收），30s 一轮扫描；回合进行中（`busy`，
  发过 `prompt` 且还没收到 `agent_settled`）不回收；任何协议记录都会刷新 `last_used`，
  所以长工具调用里的静默不会把它算成空闲。
- **退出**：关 stdin = 有序退出；`stop()` 优雅等待，超时 kill。
- **分帧**：只按 `\n` 切分并剥掉可选的 `\r`；U+2028/U+2029 在 JSON 字符串里合法，
  Node 的 `readline` 会误切，所以不用它。
- **已知边界**：硬杀 hub（SIGKILL）不会给子进程收尾（子进程在独立 session 里），
  留下的孤儿仍写着同一份 `.jsonl`，新 hub 续接该文件时两者可能同时追加。
  systemd 的 SIGTERM 走 `stop_all()`，不存在这个问题；真的硬杀之后请手动
  `pkill -f "pi --mode rpc"`（或 `POST /api/pi/stop`）再继续。

## 3. 配置（`config.json` 的 `pi` 段）

| 键 | 默认 | 说明 |
|---|---|---|
| `enabled` | `false` | 关闭时所有路由 409，`units()` 返回空 |
| `command` | `[]` | argv 前缀，空 = `["pi"]`；`.js` 结尾自动用 `node` 启动 |
| `node` | `"node"` | 启动 JS 入口时的解释器 |
| `args` | `[]` | 追加在 `--mode rpc` 之后的参数 |
| `provider` / `model` | `""` | 透传 `--provider/--model` |
| `session_ttl_s` | `1800` | 空闲回收；0 = 永不 |
| `max_processes` | `4` | 并发上限，超出淘汰 LRU |
| `startup_timeout_s` | `20` | 握手超时 |
| `command_timeout_s` | `120` | 单条命令超时 |
| `env` | `{}` | 子进程环境（provider key 等），公开配置里按密钥字段脱敏 |

生产示例（本机 vendor 的 CLI）：

```json
{"pi": {"enabled": true,
        "command": ["/usr/bin/node", "/home/nihao/.pi/agent/vendor/pi-cli/cli.js"],
        "args": ["--no-mcp", "--no-extensions"]}}
```

pi 1.7.0 要求 **Node ≥ 22.19**。`GET /api/pi/status` 里的 `available` 只探测可执行文件是否存在，
不会 spawn。

## 4. 路由（扩展契约，未改 `web/api.py`）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| POST | `/api/pi/command` | operator | `{project_id, command:{type,...}}`，转发任意 pi 命令 |
| POST | `/api/pi/stop` | operator | 关掉一个项目的 pi 进程 |
| POST | `/api/pi/ui/respond` | operator | 回 `extension_ui_request`（confirm/select/input/editor） |
| GET | `/api/pi/state` | 已登录 | `get_state` |
| GET | `/api/pi/thread` | 已登录 | `get_messages`（权威对话） |
| GET | `/api/pi/models` | 已登录 | `get_available_models` |
| GET | `/api/pi/status` | 已登录 | runtime 表：enabled/available/processes |

`extension_ui_response` 只能走 `/api/pi/ui/respond`；`command` 路由会拒绝它。
pi 返回 `success:false` 的命令映射为 400，进程不可用映射为 503，配置禁用映射为 409。

## 5. 事件投影（`bridge.py`）

所有事件带 `project_id`，`source = pi.<project_id>`：

| pi 记录 | SFO 事件 | 持久化 |
|---|---|---|
| `message_update/assistantMessageEvent.text_delta` | `pi.delta` | 否（`*.delta` 自动 ephemeral） |
| `thinking_delta` | `pi.thinking.delta` | 否 |
| `toolcall_start/end` | `pi.toolcall.start/end` | 是 |
| `tool_execution_start` | **`pi.tool.start`**（审计） | 是 |
| `tool_execution_update` | `pi.tool.delta` | 否 |
| `tool_execution_end` | **`pi.tool.end`**（审计：`is_error`/`duration_ms`/输出片段） | 是 |
| `extension_ui_request` | `pi.ui.request` | 是（等应答） |
| `agent_start/agent_end/agent_settled` | `pi.run.start` / `pi.run.end` / `pi.settled` | 是 |
| `compaction_start/end` | `pi.compaction.start/end` | 是 |
| 其它 | `pi.event` | 是 |

`message_start`/`message_end`/`turn_start`/`turn_end` 不转发（UI 用 `get_messages` 对账）。
审计字段统一 `_clip` 到 4000 字符，避免一条命令把事件日志撑爆。

## 6. 安全姿态（A：操作员自有终端）

- pi 的 `bash`/`write` 在项目 workspace 内**直接执行**，不经过 `approval.0`。
- 兜底是**只有 operator 能 spawn / 下发命令**（写路由全部 `operator` 门禁，403 fail-closed）。
- 每次工具执行都有持久审计事件，事后可查。
- Phase 3 才引入"pi 工具调用挂 SFO 审批"的扩展桥；那需要 pi 扩展里做同步等待 RPC。

## 7. 测试

`tests/test_pi_agent.py`（11 个）：用假 pi 进程跑同一套 JSONL 协议，覆盖
流式增量与 U+2028 分帧、CRLF、工具审计事件、事件持久化/短暂性、`get_state`/`get_messages`、
失败命令 400、viewer 403、禁用 409、可执行文件缺失 503、空闲回收、unit/health、UI 应答、配置校验。

```bash
scripts/test-report.sh tests/test_pi_agent.py
```

## 8. 界面（Phase 2，已落地）

`#/pi` 是项目选择页，`#/pi/<project>` 是一个项目的 pi 会话；导航放在「工作区」组里。

| 文件 | 职责 |
|---|---|
| `webui/src/screens/pi/index.tsx` | 页面骨架：header（模型/压缩/刷新/结束进程）、对话流、右侧现场面板 |
| `webui/src/screens/pi/usePiSession.ts` | 会话状态：`get_state`/`get_messages` 回填 + 折叠 `pi.*` 事件 + `pi.settled` 对账 |
| `webui/src/screens/pi/types.ts` | `AgentMessage` → 视图模型（text/thinking/toolResult 合并）、draft 折叠、模型列表归一化 |
| `webui/src/screens/pi/ToolCards.tsx` | `ChatToolCalls` 摘要 + 审计面板的最近工具列表 |
| `webui/src/screens/pi/UiRequestCard.tsx` | `confirm/select/input/editor` 交互卡，回 `/api/pi/ui/respond` |
| `webui/src/i18n/keys/pi.ts` | zh/en 双份字典 |

- 打开页面即 `get_state`（会拉起进程）；`pi.enabled=false` 时后端 409，页面显示「pi 未启用」。
- viewer 身份隐藏输入框（后端写路由同时 403，双保险）。
- 流式：`pi.delta` / `pi.thinking.delta` 只进 draft（ephemeral 事件），`pi.settled` 后用
  `get_messages` 覆盖，断线重连也不会丢消息。
- 工具卡片：`pi.tool.start/delta/end` 按 `tool_call_id` 合并成一张卡，状态/输出/耗时可见。
- 构建：`webui && npm run typecheck && npm run build:assets`（产物进 `stackflowos/webassets`，运行时不需 Node）。

## 9. 后续

1. **Phase 3（审批桥 + 计费）**：pi 扩展拦截 `tool_call` → hub `approval.request`（姿态 B）；
   `get_session_stats` 的 token/成本回写 `ai/telemetry.py`；归档项目时杀进程。
2. 部署：`doctor` 增加 "pi 未安装 → 该屏隐藏"；`pi.enabled` 默认关闭，不影响无 Node 的最小安装。
