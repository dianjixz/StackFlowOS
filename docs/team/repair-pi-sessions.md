# pi 屏「新会话」按钮与 i18n 基线红项修复

> 任务：`task-3` + `task-7`（owner：`pi-sessions`）
> 分支：`feat/chat-rolling-summary`（基线 `52f3f24`）
> 写域：`webui/src/screens/pi/**`、`webui/src/i18n/keys/pi.ts`、`webui/src/i18n/extra.ts`、
> `webui/tests/**`、`tests/test_front_pi_session.py`（新）、`tests/test_pi_agent.py`、
> `stackflowos/pi_agent/runtime.py`（task-7 续修）、本文件。
> 未改：其他 screen、`stackflowos/pi_agent/api.py`、`stackflowos/web/api.py`、`app.py`、
> `llm.py`、`stackflowos/webassets/**`（本任务未运行任何构建，也未做 git 写操作）。

## 1. 结论

- pi 项目页 `#/pi/<project>` 的 header 新增「新会话」按钮，调用已有的
  `usePiSession.newSession()` → `POST /api/pi/command {project_id, command:{type:"new_session"}}`，
  成功后清空 `messages` / `draft` / `uiRequests` 并强制刷新 `state`/`thread`/`models`/`status`，
  右侧会话卡随之显示新的 Session ID 与消息数 0。
- 新增「停止本轮」header 按钮（`pi.action.abort`），与输入框的停止按钮共用 `abort()`；
  停止失败时保留 busy 状态并 toast 报错，不再假装已停。
- 对「新会话 ↔ refresh / settle 对账 / SSE 事件」竞态做了显式隔离：
  epoch 版本号拒绝旧响应、重置单飞刷新、重建 settle 合并器、清 pending 缓冲与定时器、
  并把 store 里旧会话事件推进游标后丢弃；旧会话的迟到数据和事件不会回灌新会话。
- 17 个基线未用 i18n 键全部处理：`nav.pi` / `app.sub.pi` 迁入 shell 字典
  `webui/src/i18n/extra.ts`；其余 15 个在 pi 屏 UI 真实落地（未删键掩盖）。
- 首次打开 `#/pi/<project>` 进程卡误报「尚未启动」：`refresh()` 原先在同一个
  `Promise.all` 里并发取 `/api/pi/state`（触发 spawn）与 `/api/pi/status`（进程表），
  后者可能先返回空表。现改为先 `state/thread/models`、再单独读 `/api/pi/status`，
  首次打开即可显示真实 PID（续修）。
- 新建空会话跨 hub 重启续回旧会话（task-7，已修复）：`PiRuntime` 将活动 `sessionId`
  原子写入 `<session_dir>/active-session.json`，spawn 时优先 `--session-id <id>`
  （不再同时传 `--session`），marker 缺失/损坏/会话打不开时回退原 `--session` 最新文件
  或全新会话；旧 `.jsonl` 永不删除。
- 新增 `tests/test_front_pi_session.py`（10 项，含续修的进程卡 PID 顺序断言）、扩展
  `tests/test_pi_agent.py`（共 +10 项，含 task-7 的 +8 项 marker 回归）与
  `webui/tests/pi-event-window.test.mjs`（+1 项）；`test_front_i18n` 由基线红转绿。
- 后端 `pi_agent/api.py` 未改（`POST /api/pi/command` 原样转发 `new_session`）；task-7
  仅改了进程层的 `stackflowos/pi_agent/runtime.py`，并用 fake pi 单测 + 真实 pi 1.7.0
  probe 验证（见 §5、§7）。

## 2. 改动清单

### 2.1 `webui/src/screens/pi/usePiSession.ts`

- `PiSessionApi` 新增 `resetting: boolean`（`new_session` 进行中）与
  `cliMissing: boolean`（`pi.enabled` 开着但可执行文件缺失，HTTP 503）。
- `refresh()` / `refreshCore()` 捕获 `sessionEpoch.current`，响应落地前校验
  `activeProject` 与 epoch；旧 epoch 的响应（含 `setLoading(false)`）直接丢弃。
  `fullRefreshInFlight` 记录 `epoch`，同项目但旧 epoch 的在途刷新不再复用。
- `newSession()` 重写：
  1. `newSessionInFlight` 防重入，`resetting` 驱动按钮 loading；
  2. `await command({ type: 'new_session' })` **成功之后**才清状态；失败只 `toastError`，
     保留当前 thread；
  3. 成功后 `sessionEpoch.current += 1`、`fullRefreshInFlight.current = null`、
     取消并重建 `coreRefresher`（避免旧会话的在途 settle 对账吞掉新对账）、
     清空 `pending` 与 flush 定时器、`drainPiEvents(eventsRef.current, projectId, eventCursor.current)`
     把 store 中旧会话事件推进游标；
  4. `setMessages([])`、`setDraft(emptyDraft())`、`setUiRequests([])`、`setBusy(false)`、
     `setError('')`，随后 `await refresh()` 取回新 Session ID / 消息数 0。
- `abort()` 改为直接 `await command({type:'abort'})`，成功才 `setBusy(false)`，失败 toast。
- `refresh` / `refreshCore` 遇到 HTTP 503 置 `cliMissing`；成功刷新时复位。
- `refresh()` 的请求顺序：先 `Promise.all([state, thread, models])`，再
  `await request<PiStatus>('/api/pi/status')`。`/api/pi/state` 会 acquire/spawn pi 进程，
  等它返回后再读进程表，`ProcessCard` 首次打开就拿到 alive PID，不再需要手动刷新。
- 新增 `eventsRef` 始终指向最新 store event tail，供命令回调在 await 之后读取最新事件。

### 2.2 `webui/src/screens/pi/index.tsx`

- header 新增「新会话」：`PlusIcon` + `t('pi.action.new_session')`，`isLoading={pi.resetting}`，
  busy/loading/unsupported/disabled/cliMissing/viewer 时禁用；busy 时 tooltip 用
  `pi.new_session.busy` 提示先停止本轮。
- header 新增「停止本轮」：`StopIcon` + `t('pi.action.abort')`，仅 busy 且可写时可用。
- 拆出 `PiProjectMissing`：`#/pi/<id>` 指向不存在或 archived 的项目时显示
  `pi.projects.missing`，不再以一个空会话死撑。
- 空 thread（非 loading / 非 busy / 无 draft / 无 error）显示 `EmptyState`：
  `pi.empty.title` + `pi.empty.text`。
- 503/`pi.cliMissing` 显示错误 Banner `pi.cli.missing`；404/409 仍走原有未启用/禁用 Banner。
- 输入区：
  - 待回答交互数量标题 `t('pi.ui.pending', { n: pendingUi })`；
  - busy 时 footer 显示 `pi.steer` Badge（提示下一条会排队 steer）；
  - `pi.sending` 时 footer 显示「发送中…」；
  - resetting 时禁用 composer。
- 消息/草稿的 thinking 区域加 `pi.thinking` 标签；busy 且只有 thinking 时不再同时渲染
  「正在输入」占位气泡（用统一的 `hasDraft` 判断）。

### 2.3 `webui/src/screens/pi/ToolCards.tsx` + `types.ts`

- `types.ts` 新增 `toolArgs(tool)`（完整参数，字符串直出、对象 pretty JSON）。
- 新增 `ToolDetail`：带 `pi.tool.args` / `pi.tool.output` 标签的参数与输出块，
  分别用于 `ChatToolCalls.resultDetail`（展开工具卡可见）和右侧「最近工具审计」列表。
- 审计列表顶部新增成功/失败计数 Badge：`pi.aside.audit.ok`、`pi.aside.audit.error`。
- 输出/参数展示做长度与 `maxLines` 有界（工具卡 1200/1600 字符，审计 400 字符）。

### 2.4 `webui/src/screens/pi/UiRequestCard.tsx`

- `select` 类型交互在选项上方显示 `pi.ui.select` 标签，标题缺省时也用 `pi.ui.select` 兜底。

### 2.5 `webui/src/screens/pi/eventWindow.mjs`

- 新增纯函数 `drainPiEvents(events, projectId, cursor)`：把已有事件推进游标并丢弃，
  供 `newSession` 做事件栅栏；已有 `consumePiEvents` 行为不变。

### 2.6 i18n

- `webui/src/i18n/extra.ts`：zh/en 各新增 `nav.pi`、`app.sub.pi`（shell 字典，manifest 使用）。
- `webui/src/i18n/keys/pi.ts`：删除上述两键；新增 `pi.new_session.busy`（busy 时按钮 tooltip，
  zh/en 成对）。
- 迁移后的键量：pi 字典 zh=62 / en=62，未用键 **0**（基线 17/63）。

### 2.7 测试

- 新增 `tests/test_front_pi_session.py`（10 项）：header 按钮接线与禁用条件、成功后清状态、
  失败不清状态、epoch/coalescer/事件栅栏、`/api/pi/status` 在 spawn 之后读取（续修）、
  503/项目缺失视图、pi 字典零未用、旧未用键仍在中英字典且被引用、shell 键迁移、
  `pi.new_session.busy` 中英对齐。
- `tests/test_pi_agent.py`：fake pi 改为有状态（`session_id` / `messages` / `messageCount`），
  解析 `--session-id` / `--session-dir`，支持 `new_session` / `switch_session` / `fork` /
  `clone` 与 `simulateCancel`、`failStateAfter`；task-3 新增 2 项
  （`test_new_session_resets_thread_and_session_state`、
  `test_new_session_works_before_the_first_prompt`），task-7 新增 8 项（见 §7.4）。
- `webui/tests/pi-event-window.test.mjs`：新增 `draining events fences off the old turn before a new session`。
- `tests/test_front_pi_stream.py` 未改，原有 4 项流式/防崩溃门禁回归通过。

### 2.8 `stackflowos/pi_agent/runtime.py`（task-7 续修，api.py 未改）

- 新增常量 `ACTIVE_SESSION_FILE = "active-session.json"`、`_SESSION_ID_RE`（pi 1.7 的
  `--session-id` 合法字符：字母/数字/`.`/`_`/`-`，首尾字母或数字，≤128）与
  `_SESSION_SWITCH_COMMANDS = {new_session, switch_session, fork, clone}`。
- marker 读写：
  - `_write_active_session`：写入 `{sessionId, sessionFile, saved_at(ms)}`，同目录临时文件 +
    `fsync` + `os.replace` 原子替换；失败只 warning、清临时文件，**不 fail 当前 RPC**。
  - `_read_active_session`：不存在返回 `None`；JSON 损坏 / id 非法 / 非 UTF-8 时 warning +
    删除 marker 再返回 `None`（回退旧逻辑）；权限等读失败 warning 并返回 `None`（保留文件）。
  - `_forget_active_session`：清 marker（`stop()` 不调用它，marker 跨 stop/重启保留）。
- `_track_active_session`（在 `command()` 成功返回前调用）：
  - 任意 `get_state` 成功响应 → 写 marker（覆盖旧值）；
  - `new_session` / `switch_session` / `fork` / `clone` 成功且 `data.cancelled is not True`
    → 立刻补发一次 `get_state`（超时 min(命令超时, 10s)）并写 marker；响应 `cancelled:true`
    或 `get_state` 失败时保持旧 marker、不报错。
- `_spawn_command`：有合法 marker → `--session-id <id>`（**不与 `--session` 同传**）；
  无 marker → 保持 `--session <最新非空 .jsonl>`。
- `acquire`：marker 会话启动失败 → warning、尝试全新会话（不带 `--session-id`/`--session`）；
  新会话成功则清 marker 并使用它；若全新 session 也失败（如可执行文件缺失）→ 保留 marker
  并抛出原异常。旧 `.jsonl` 任何路径都不删除。

## 3. i18n 迁移/消费表

| 键 | 基线状态 | 修复后落点 |
| --- | --- | --- |
| `nav.pi` | 未用（仅 `shell/manifest.ts` 引用，不计入屏内使用） | 迁至 `webui/src/i18n/extra.ts`（zh/en） |
| `app.sub.pi` | 未用（同上） | 迁至 `webui/src/i18n/extra.ts`（zh/en） |
| `pi.action.new_session` | 未用 | header「新会话」主按钮（`screens/pi/index.tsx`） |
| `pi.action.abort` | 未用 | header「停止本轮」按钮（`screens/pi/index.tsx`） |
| `pi.empty.title` | 未用 | 空会话 `EmptyState` 标题 |
| `pi.empty.text` | 未用 | 空会话 `EmptyState` 说明 |
| `pi.sending` | 未用 | composer footer，prompt 提交在途时显示「发送中…」 |
| `pi.steer` | 未用 | composer footer，busy 时显示「排队」Badge |
| `pi.thinking` | 未用 | 历史消息与实时草稿的思考区标签 |
| `pi.tool.args` | 未用 | `ToolDetail` 参数标签（工具卡展开 + 审计列表） |
| `pi.tool.output` | 未用 | `ToolDetail` 输出标签（工具卡展开 + 审计列表） |
| `pi.aside.audit.ok` | 未用 | 审计列表「成功 N」Badge |
| `pi.aside.audit.error` | 未用 | 审计列表「失败 N」Badge |
| `pi.ui.pending` | 未用 | 待回答交互数量标题「{n} 个待回答的交互」 |
| `pi.ui.select` | 未用 | `UiRequestCard` select 类型标签/默认标题 |
| `pi.projects.missing` | 未用 | 项目不存在/已归档视图 `PiProjectMissing` |
| `pi.cli.missing` | 未用 | HTTP 503 / `cliMissing` 错误 Banner |
| `pi.new_session.busy` | 新增 | busy 时「新会话」按钮 tooltip（zh/en 成对） |

## 4. 新会话时序与竞态处理

```
点击「新会话」
  └─ newSession()（resetting=true，防重入）
       ├─ POST /api/pi/command {type:"new_session"}   ← 失败：toast，保留旧 thread
       └─ 成功：
            ├─ sessionEpoch += 1                       ← 旧 refresh / refreshCore 响应全部作废
            ├─ fullRefreshInFlight = null              ← 不复用旧单飞刷新
            ├─ coreRefresher 取消 + 重建               ← 旧 settle 对账不吞新对账
            ├─ pending 清空 + flush 定时器清理
            ├─ drainPiEvents(...)                      ← 游标越过 store 中旧会话事件
            ├─ messages/draft/uiRequests/busy/error 清空
            └─ await refresh()                         ← 新 Session ID / messageCount=0 / thread=[]
```

- 旧会话迟到的 HTTP 响应因 epoch 不匹配被丢弃；
- 旧会话已进 store 的事件被游标栅栏丢弃；命令响应之后的新事件（seq 更高）正常流入；
- 按钮在 busy / loading / 不可用 / viewer 时禁用，避免在回合进行中重置。

## 5. 验证证据

环境：仓库根 `/home/nihao/work/workspace/StackFlowOS`，`node v26.14.0`（PATH 中 `npx`）。

```text
$ cd webui && npx tsc -b --noEmit
TSC_EXIT:0

$ cd webui && npm test
✔ event cursor never replays the stored tail after thousands of events
✔ settled reconciliation is debounced and single-flight
✔ project filtering happens before the cursor advances
✔ draining events fences off the old turn before a new session
tests 4 / pass 4 / fail 0

$ python3 -m pytest -q tests/test_front_i18n.py tests/test_front_pi_stream.py tests/test_pi_agent.py tests/test_front_pi_session.py
47 passed

$ python3 -m pytest -q tests/test_pi_agent.py tests/test_front_pi_session.py tests/test_front_pi_stream.py
40 passed
```

- 修复前基线：`tests/test_front_i18n.py` 红，
  `pi: 17/63 keys unused: ['app.sub.pi','nav.pi','pi.action.abort','pi.action.new_session',
  'pi.aside.audit.error', ...]`；修复后 pi 键 62 个、未用 0。
- 续修（进程卡 PID）：`tests/test_front_pi_session.py::test_runtime_status_is_read_after_state_spawns_the_process`
  断言 `state/thread/models` 批里不含 `/api/pi/status`，且 status 请求位于该批之后、`setStatus` 之前。
- `tests/test_pi_agent.py` 的 fake pi 端到端验证：prompt 后 `sessionId=s-1, messageCount=2`，
  发 `new_session` 后返回 `command=new_session`，随后 `get_state` 得到 `sessionId=s-2,
  messageCount=0`，`get_thread` 得到 `messages=[]`；未首轮对话前直接 `new_session` 也可用。
- task-7 真实 pi 1.7.0 端到端 probe（隔离 `/tmp`、经本仓库 `PiRuntime`、不调模型）：
  `new_session` 返回 `{'cancelled': False}`；marker 写入 `sessionId=01a28207-...` 且
  `sessionFile` 尚不存在、`saved_at` 为 int；换新 `PiRuntime` 模拟 hub 重启后 acquire 的
  argv 含 `--session-id 01a28207-...`、不含 `--session`，`get_state` 返回同一 sessionId、
  `messageCount=0`。
- 未运行全量 pytest；未运行任何覆盖 `stackflowos/webassets` 的构建。

> 注：验收期间有并行 teammate 正在编辑 `stackflowos/app.py` / `agents/*`（`_reconcile_stale_agents`
> 临时缺失）；该窗口内 `test_pi_agent.py` 曾在 App 启动阶段报 `AttributeError`，与 pi 改动无关。
> 并行改动落定后已复跑确认。

## 6. 残余风险 / 后续

1. **真实 pi 二进制不在本 shell 的 PATH**，但 lead 配置的是
   `/home/nihao/.nvm/versions/node/v24.21.0/lib/node_modules/@earendil-works/pi-coding-agent`
   （pi **1.7.0**）。`new_session` 的后端往返用协议替身验证，另用真实 pi 1.7.0 的 `--mode rpc`
   probe 确认：`new_session` 返回 `{"cancelled": false}`，随后 `get_state` 返回新的
   `sessionId` / `sessionFile`（详见 §7）；若真实 pi 在 `new_session` 返回 `success:false`，
   前端会 toast 且保留旧会话（不会误清空）。
2. **busy 时禁用「新会话」**：这是有意的防竞态取舍；操作员需先点「停止本轮」或等回合结束。
   若产品希望 busy 时也允许强切，需要后端先 abort 再 new_session 的原子命令。
3. **CLI 缺失仅在 HTTP 503 时识别**；若 pi 进程已存活而之后二进制被移除，会话仍可用并保持显示。
4. **项目归档判定依赖 store 中 `project.status`**：归档后若 store 未刷新，页面可能短暂仍按旧状态显示，
   下一次 `/api/state` 刷新后进入 `pi.projects.missing`。
5. **工具输出/参数展示有额外截断**（工具卡 1200/1600 字符、审计 400 字符、`maxLines`）；后端
   bridge 本身也有 `_clip`，完整输出以事件/审计流为准。
6. **构建产物未由本任务更新**：`stackflowos/webassets/**` 需 lead 统一构建后再做浏览器验收
   （本任务不运行构建，避免覆盖并行产物）。
7. **并行 teammate 改动**：`tests/test_pi_agent.py` 依赖的 `App` 启动链路正在被其他任务修改；
   若合并顺序变化导致 `_reconcile_stale_agents` 等接口变动，需要 lead 统一复跑
   `tests/test_pi_agent.py`。
8. **新建空会话跨 hub 重启会续回旧会话**：已由 task-7 修复（`active-session.json` +
   `--session-id`，见 §7）；残余边界见 §7.5。

## 7. 新建空会话跨重启：active-session marker（task-7，已修复）

### 7.1 现象与根因

实测链路（浏览器 + 真实 pi 1.7.0）：

1. 在 `#/pi/p-3` 点「新会话」成功，前端清空消息并刷新到新的空会话；
2. pi 的 `new_session` 只切换内存中的新会话：`get_state` 已返回新的 `sessionId` 与
   `sessionFile` 路径，但 **`.jsonl` 文件要等首条 prompt 之后才写到磁盘**
   （`.stackflowos/pi/p-3` 下没有新文件）；
3. 此时 hub 重启或 pi 子进程被回收，`PiRuntime.acquire` → `_resume_target` 只扫描
   `*.jsonl` 且要求 `st_size > 0`，于是选中上一个旧会话文件（实测旧 872 条会话）并
   `--session <旧文件>` 续回——用户看到「新建会话失败/旧会话复活」。

### 7.2 真实 pi 1.7.0 行为 probe（2026-12-17，/tmp 隔离目录，未调用模型）

```text
# 空启动 get_state：有 sessionId/sessionFile，但 sessions/ 下无任何文件
# new_session：response {"cancelled": false}；再次 get_state：sessionId 变为新 UUID，
#               sessionFile 指向新路径，但磁盘仍无 .jsonl
# 手工构造一条消息的 2020 年时间戳 session 文件，用 --session-id <id> 启动：
#   get_state 返回同一 id、messageCount=1；get_messages 返回 1 条
#   即 --session-id 能按 id 找到已有 session 文件（不依赖文件名时间戳）
# 用 --session-id <新 id> 且无文件启动：
#   get_state 返回该 id、messageCount=0（按 id 创建空会话，同样暂不落盘）
```

pi 1.7.0 文档（`docs/cli.md` / `docs/rpc-commands.md`）也明确：

- `--session-id <id>`：打开当前目录中该 id 的已有 session，否则创建；**不能与
  `--session` / `--continue` / `--resume` 同用**；id 允许字母、数字、`.`、`_`、`-`。
- `new_session` 可被 extension 的 `session_before_switch` 取消，响应
  `data.cancelled` 为 `true` 时表示未切换。

### 7.3 已落地方案（`stackflowos/pi_agent/runtime.py`，`api.py` 未改）

1. **记录活动会话**：
   - `PiRuntime.command()` 成功后调用 `_track_active_session`：任意 `get_state` 成功响应
     直接写 marker；`new_session` / `switch_session` / `fork` / `clone` 成功且
     `data.cancelled is not True` 时，立即补发一次 `get_state` 并写 marker，保证命令返回前
     marker 已落盘；`cancelled:true` 或 `get_state` 失败时保留旧 marker、不报错。
   - marker 位置 `<session_dir>/active-session.json`（`state_dir/pi/<project_id>`，即
     `--session-dir`；pi 只读取 `*.jsonl`，不会把 json 当会话），内容
     `{sessionId, sessionFile, saved_at(epoch ms)}`，无敏感信息。
   - 写入：同目录临时文件 → `fsync` → `os.replace` 原子替换；失败只 warning + 清理临时
     文件，**不影响本次 RPC 成功返回**。
   - 读取：`sessionId` 用 pi 1.7 合法字符正则校验（首尾字母/数字、≤128）；JSON 损坏 /
     id 非法 / 非 UTF-8 → warning + 删除 marker + 回退旧逻辑；权限等读失败 → warning +
     保留文件并回退旧逻辑。
2. **spawn 优先 marker**：`_spawn_command` 有合法 marker 时用 `--session-id <id>`，
   **不再同时传 `--session`**；无 marker 保持 `_resume_target()` 选最新非空 `.jsonl` 的
   原逻辑（已有状态无痛兼容）。marker 指向空新会话（文件尚未落盘）时，`--session-id`
   按 id 重建同一空会话；首条 prompt 落盘的 `*.jsonl` 之后也由同一 id 加载。
3. **失效回退**：marker 对应会话 spawn 失败（损坏/被删/不兼容）→ warning，尝试不含
   `--session-id`/`--session` 的全新会话；成功则清 marker 并继续，若全新会话也失败
   （如可执行文件缺失）→ 保留 marker 并抛出原异常，避免瞬态故障误清状态。
4. **生命周期/并发**：`stop()` 只关进程、不删 marker；归档/删除项目不特殊处理（状态目录
   随项目状态保留，marker 无副作用）；旧 `.jsonl` 任何路径都不删除；marker 写入原子，
   并发 `new_session` 以最后一次成功 `get_state` 为准（UI 侧 `newSessionInFlight` 已防重入）；
   `new_session` 与 close/refresh 竞态下，`get_state` 失败保留旧 marker 且不使命令失败。

### 7.4 回归测试与证据

`tests/test_pi_agent.py` 由 18 项增至 **26 项**（task-7 新增 8 项，fake pi 解析
`--session-id` / `--session-dir` 并支持 `simulateCancel` / `failStateAfter`）：

- `test_new_session_marker_keeps_empty_session_across_restart`：旧 `.jsonl` 存在时 new_session
  写 marker → 换全新 `PiRuntime` 模拟 hub 重启 → argv 为 `--session-id s-2`、无 `--session`，
  `get_state` 仍为 `s-2`、`messageCount=0`、thread 空；旧 `.jsonl` 保留且内容不变；
- `test_new_session_cancelled_does_not_move_marker`：`data.cancelled:true` 不改 marker；
- `test_session_switch_updates_marker`：`switch_session` 成功后 marker 跟随新 session；
- `test_state_failure_after_switch_keeps_previous_marker`：切换后 `get_state` 失败，命令仍
  成功且旧 marker 保留；
- `test_corrupt_or_invalid_marker_falls_back_to_latest_session`：坏 JSON / 非法 id / 非 UTF-8
  / 缺失 marker 均回退 `--session <最新非空 .jsonl>`，损坏 marker 被清；
- `test_broken_marker_session_falls_back_to_fresh`：marker 指向无法启动的会话 → 清 marker、
  起全新会话、不续回旧 `.jsonl`、不删旧文件；
- `test_active_markers_are_isolated_per_project`：两个项目 marker 互不影响；
- `test_marker_write_failure_does_not_fail_new_session`：`os.replace` 失败时 new_session 仍
  200、marker 不存在、临时文件已清理。

原有 3 项会话续接测试同步加断言：无 marker 时不得出现 `--session-id`（普通启动行为不变）；
`_resume_target` 最新非空 `.jsonl` 逻辑仍通过。真实 pi 1.7.0 经 `PiRuntime` 的 probe 结果见 §5。

### 7.5 残余边界

1. `new_session` 成功后若补发的 `get_state` 失败（进程刚崩/超时），按需求保留旧 marker：
   此窗口内若立刻重启，仍可能续回旧会话；下一次成功 `get_state` 会自动修正 marker。
2. extension 取消 `new_session` 时响应 `success:true` + `data.cancelled:true`：后端不移动
   marker，但前端目前未判断 `cancelled`（会先清空再 refresh 回旧会话）。当前配置
   `--no-extensions` 不会触发；启用 extensions 前应补前端判断。
3. marker 指向的会话文件被人工删除后重启：`--session-id` 会按同一 id 重建空会话（安全，
   不会续回其它旧会话）；如用户期望打开别的旧会话，当前 UI 尚无会话选择器。
4. marker 因权限不可读时保留原文件并回退旧 `--session` 逻辑；修复权限后下次刷新 `get_state`
   会重写 marker。
5. 空新会话的 `resumed_from` 状态字段会显示预期的 `sessionFile` 路径（文件尚未落盘），属
   信息展示差异，不影响行为。
