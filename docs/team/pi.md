# pi agent 集成（pi）

> 当前状态：Phase 1 控制面 + Phase 2 屏幕已落地。pi 作为**操作员自己的终端**跑在
> 项目工作区里，每次工具执行写审计，但**不走** `approval.0`（Posture A）。
> Phase 3 的审批桥/计费尚未排期，见文末；生命周期、备份覆盖与首屏行为见 §2/§9。
>
> 所有权：`stackflowos/pi_agent/**`、`tests/test_pi_agent.py`、本文档。
> 为接入生命周期与配置，`config.py`（`PiCfg`）、`extensions.py`（扩展注册 +
> `on_project_closed` 钩子）与 `app.py`（项目归档/删除/完成时调用
> `notify_project_closed`）有最小改动；`web/api.py`、`l2/**` 未改。pi 路由全部走
> 扩展 `routes()`；pi 会话与 `agent-context.db` 已纳入 `observability/backup.py`
> 的备份覆盖。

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
   │  --session-id = active-session.json 记录的会话 │
   │  --session  = 无标记时回退到最新 .jsonl          │
   │  stdin/stdout = JSONL（按 LF 切，不用 readline）│
   │  stderr       = 诊断日志，绝不当协议解析         │
   └─ on_record(project_id, record) ──▶ EventLog
```

- **一个项目一个进程**，`acquire()` 惰性拉起；`max_processes` 满时淘汰最久未用的。
- **首屏会拉起进程**：`GET /api/pi/state` 与其它 `_forward` 命令一样，经
  `PiRuntime.command()` → `acquire()`；进程不存在时先 spawn 并 `get_state` 握手。
  这是有意设计——首屏就能看到 PID/进程，而不是假离线；代价是打开 pi 屏会实际启动
  一个 Node 子进程。
- **会话续接**：进程被回收/淘汰/崩溃/hub 重启后，优先用 `--session-id` 重开
  `active-session.json` 记录的会话（包括 pi 还没写盘的“新空会话”；pi 不允许
  `--session-id` 与 `--session` 同时出现）；没有标记或标记不可用时用
  `--session <最新非空 .jsonl>` 回退。`--session-dir` 只决定**存到哪**，
  不负责续上；没有续接时屏幕会看起来像「刷新一下历史没了」。
  最新会话文件打不开时（被删、损坏、cwd 已变）记一条 warning 并以新会话兜底，
  不让一个坏文件把整个项目的屏幕顶死。
- **就绪判定**：spawn 后立刻发 `get_state` 当握手，超时即杀掉并报 `Unavailable`。
- **命令相关性**：`id` 由 runtime 生成，调用方传入的 `id` 会被丢弃。
- **超时**：`command_timeout_s`，超时抛 `Timeout`（HTTP 504）。
- **回压**：写 stdin 后 `await drain()`。
- **空闲回收**：`session_ttl_s`（0 = 不回收），30s 一轮扫描；回合进行中（`busy`，
  发过 `prompt` 且还没收到 `agent_settled`）不回收；任何协议记录都会刷新 `last_used`，
  所以长工具调用里的静默不会把它算成空闲。
- **退出**：关 stdin = 有序退出；`stop()` 优雅等待，超时 kill。
- **项目关闭**：归档、删除、完成项目时，`App` 调用
  `extensions.notify_project_closed` → `PiExtension.on_project_closed` →
  `runtime.stop(project_id)`；删除项目时在清理 workspace 之前停止，避免子进程继续
  写已删除目录。`POST /api/pi/stop` 可手动停一个项目；`stop_all()` 在 hub 正常关闭时
  执行。
- **无 SFO 沙箱**：pi 子进程以 hub 的 OS 用户、完整环境（叠加 `pi.env`）运行，SFO
  不对 pi 的工具执行施加 Landlock/bwrap 或审批；pi 的动作受 pi 自身权限与
  operator-only 门禁约束，审计是事后可查。
- **分帧**：只按 `\n` 切分并剥掉可选的 `\r`；U+2028/U+2029 在 JSON 字符串里合法，
  Node 的 `readline` 会误切，所以不用它。
- **已知边界**：硬杀 hub（SIGKILL）不会给子进程收尾（子进程在独立 session 里），
  留下的孤儿仍写着同一份 `.jsonl`，新 hub 续接该文件时两者可能同时追加。
  systemd 的 SIGTERM 走 `stop_all()`，不存在这个问题；真的硬杀之后请手动
  `pkill -f "pi --mode rpc"`（或 `POST /api/pi/stop`）再继续。
- **备份**：`<state>/pi/`（会话 `.jsonl` + `active-session.json`）已纳入
  `sfo backup` 的 `_INCLUDE_ENTRIES`；备份只做文件拷贝，不是一致性快照。

## 3. 配置（`config.json` 的 `pi` 段）

| 键 | 默认 | 说明 |
|---|---|---|
| `enabled` | `false` | 关闭时所有路由 409，`units()` 返回空；配置热更新关闭时会 `stop_all()` |
| `command` | `[]` | argv 前缀，空 = `["pi"]`；`.js` 结尾自动用 `node` 启动 |
| `node` | `"node"` | 启动 JS 入口时的解释器 |
| `args` | `[]` | 追加在 `--mode rpc` 之后的参数 |
| `provider` / `model` | `""` | 透传 `--provider/--model` |
| `session_ttl_s` | `1800` | 空闲回收；0 = 永不 |
| `max_processes` | `4` | 并发上限，超出淘汰 LRU |
| `startup_timeout_s` | `20` | 握手超时 |
| `command_timeout_s` | `120` | 单条命令超时 |
| `env` | `{}` | 子进程环境（provider key 等），公开配置里按密钥字段脱敏 |

生产示例（本机安装的 CLI；实际路径以 `which pi` 或 npm 安装位置为准）：

```json
{"pi": {"enabled": true,
        "command": ["/usr/bin/node", "/opt/pi-cli/cli.js"],
        "args": ["--no-mcp", "--no-extensions"]}}
```

pi 1.7.0 要求 **Node ≥ 22.19**。`GET /api/pi/status` 里的 `available` 只探测可执行文件
是否存在，不会 spawn；真正会 spawn 的是 `GET /api/pi/state`/`thread`/`models` 或
`POST /api/pi/command` 这类会 `acquire()` 的调用。

## 4. 路由（扩展契约，未改 `web/api.py`）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| POST | `/api/pi/command` | operator | `{project_id, command:{type,...}}`，转发任意 pi 命令 |
| POST | `/api/pi/stop` | operator | 关掉一个项目的 pi 进程 |
| POST | `/api/pi/ui/respond` | operator | 回 `extension_ui_request`（confirm/select/input/editor） |
| GET | `/api/pi/state` | 已登录 | `get_state`（首屏调用，会拉起/握手进程） |
| GET | `/api/pi/thread` | 已登录 | `get_messages`（权威对话） |
| GET | `/api/pi/models` | 已登录 | `get_available_models` |
| GET | `/api/pi/status` | 已登录 | runtime 表：enabled/available/processes |

`extension_ui_response` 只能走 `/api/pi/ui/respond`；`command` 路由会拒绝它。
pi 返回 `success:false` 的命令映射为 400，进程不可用映射为 503，配置禁用映射为 409。
写路由全部要求 operator 角色（viewer 403），读路由已登录即可。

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
ephemeral 事件经 `/api/events/stream?since=0` 的内存尾窗口仍可能被实时看到，但不会
落盘、持久化回放会跳过（见 `docs/known-limitations.md` 第 13 条）。

## 6. 安全姿态（A：操作员自有终端）

- pi 的 `bash`/`write` 在项目 workspace 内**直接执行**，不经过 `approval.0`。
- 兜底是**只有 operator 能 spawn / 下发命令**（写路由全部 `operator` 门禁，403 fail-closed）；
  读路由已登录可读（viewer 可看会话但不显示输入框，写请求在后端 403）。
- 每次工具执行都有持久审计事件，事后可查。
- pi 子进程不套用 SFO 的 `security.sandbox`；它拥有与 hub 相同的 OS 用户权限。
- 这是有意的信任选择，和系统助手的 `shell.exec` 同类；登记在
  `docs/known-limitations.md` 第 7 条。
- Phase 3 才引入"pi 工具调用挂 SFO 审批"（Posture B）与计费；那需要 pi 扩展里做
  同步等待 RPC，当前未排期。

## 7. 测试

`tests/test_pi_agent.py`（数量随本轮修复增长，以文件为准）：用假 pi 进程跑同一套
JSONL 协议，覆盖流式增量与 U+2028 分帧、CRLF、工具审计事件、事件持久化/短暂性、
`get_state`/`get_messages`、失败命令 400、viewer 403、禁用 409、可执行文件缺失 503、
空闲回收、会话续接（含空会话标记）、unit/health、UI 应答、配置校验、项目关闭时停进程
（`on_project_closed`）等；备份包含 `pi/` 的回归在 `tests/test_ops_backup.py`。

```bash
./scripts/test-report.sh tests/test_pi_agent.py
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

- 打开页面即 `get_state`（会拉起/握手进程，见 §2）；`pi.enabled=false` 时后端 409，
  页面显示「pi 未启用」；CLI 不可用时 `available=false`，`pi.0` 单元显示 degraded。
- viewer 身份隐藏输入框（后端写路由同时 403，双保险）。
- 流式：`pi.delta` / `pi.thinking.delta` 只进 draft（ephemeral 事件），`pi.settled` 后用
  `get_messages` 覆盖，断线重连也不会丢消息。
- 工具卡片：`pi.tool.start/delta/end` 按 `tool_call_id` 合并成一张卡，状态/输出/耗时可见。
- 构建：`cd webui && npm run typecheck && npm run build:assets`（产物进
  `stackflowos/webassets`，运行时不需 Node）；或仓库根 `./scripts/build_webui.sh`。
- 测试：`cd webui && npm test`（含 `tests/pi-event-window.test.mjs` 等 node:test 行为
  测试）；后端 pi 相关测试见 §7。

## 9. 后续

1. **Phase 3（审批桥 + 计费）**：pi 扩展拦截 `tool_call` → hub `approval.request`
   （姿态 B）；`get_session_stats` 的 token/成本回写 `ai/telemetry.py`。当前未排期。
2. 部署：`doctor` 尚未把 "pi 未安装" 并入统一诊断；`pi.enabled` 默认关闭，不影响
   无 Node 的最小安装；`pi.0` 单元/health 会报告 `available` 与进程数。
3. **已落地、无需再排期**：归档/删除/完成项目停止 pi 进程（`on_project_closed`）、
   `GET /api/pi/state` 首屏拉起/握手、会话标记续接、备份包含 `pi/`。
