# pi 屏「新会话」按钮与 i18n 基线红项修复

> 任务：`task-3`（owner：`pi-sessions`）
> 分支：`feat/chat-rolling-summary`（基线 `52f3f24`）
> 写域：`webui/src/screens/pi/**`、`webui/src/i18n/keys/pi.ts`、`webui/src/i18n/extra.ts`、
> `webui/tests/**`、`tests/test_front_pi_session.py`（新）、`tests/test_pi_agent.py`、本文件。
> 未改：其他 screen、`stackflowos/pi_agent/**`、`stackflowos/web/api.py`、`app.py`、`llm.py`、
> `stackflowos/webassets/**`（本任务未运行任何构建，也未做 git 写操作）。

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
- 新增 `tests/test_front_pi_session.py`（9 项）、扩展 `tests/test_pi_agent.py`（+2 项）与
  `webui/tests/pi-event-window.test.mjs`（+1 项）；`test_front_i18n` 由基线红转绿。
- 后端 `pi_agent` 未改：`POST /api/pi/command` 已原样转发 `new_session`；用协议替身
  （fake pi）验证了命令转发、新 Session ID 与空 thread 的端到端往返（见 §5）。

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

- 新增 `tests/test_front_pi_session.py`（9 项）：header 按钮接线与禁用条件、成功后清状态、
  失败不清状态、epoch/coalescer/事件栅栏、503/项目缺失视图、pi 字典零未用、旧未用键仍在
  中英字典且被引用、shell 键迁移、`pi.new_session.busy` 中英对齐。
- `tests/test_pi_agent.py`：fake pi 改为有状态（`session_id` / `messages` / `messageCount`），
  支持 `new_session`；新增 `test_new_session_resets_thread_and_session_state` 与
  `test_new_session_works_before_the_first_prompt`。
- `webui/tests/pi-event-window.test.mjs`：新增 `draining events fences off the old turn before a new session`。
- `tests/test_front_pi_stream.py` 未改，原有 4 项流式/防崩溃门禁回归通过。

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
38 passed
```

- 修复前基线：`tests/test_front_i18n.py` 红，
  `pi: 17/63 keys unused: ['app.sub.pi','nav.pi','pi.action.abort','pi.action.new_session',
  'pi.aside.audit.error', ...]`；修复后 pi 键 62 个、未用 0。
- `tests/test_pi_agent.py` 的 fake pi 端到端验证：prompt 后 `sessionId=s-1, messageCount=2`，
  发 `new_session` 后返回 `command=new_session`，随后 `get_state` 得到 `sessionId=s-2,
  messageCount=0`，`get_thread` 得到 `messages=[]`；未首轮对话前直接 `new_session` 也可用。
- 未运行全量 pytest；未运行任何覆盖 `stackflowos/webassets` 的构建。

> 注：验收期间有并行 teammate 正在编辑 `stackflowos/app.py` / `agents/*`（`_reconcile_stale_agents`
> 临时缺失）；该窗口内 `test_pi_agent.py` 曾在 App 启动阶段报 `AttributeError`，与 pi 改动无关。
> 并行改动落定后已复跑确认。

## 6. 残余风险 / 后续

1. **真实 pi 二进制未在本机安装**（`which pi` 不存在）：`new_session` 的后端往返用协议替身验证，
   真实 pi 1.7 rpc-mode 的响应细节（是否额外发 `session`/`agent_settled` 事件、是否即时更新
   `get_state.messageCount`）需 lead 在浏览器用真实 pi 复验。若真实 pi 在 `new_session` 返回
   `success:false`，前端会 toast 且保留旧会话（不会误清空）。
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
