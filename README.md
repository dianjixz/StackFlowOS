# StackFlowOS

**一个给 Agent 住的系统。**

不是更好的聊天软件，也不是又一个任务看板。它把 Agent 当成"住在机器里的进程"：
有地址、有生命周期、有资源租约、有失败域、有审计，所有高风险动作走统一审批口。

- 对话是入口，工作面板是现场（`对话 + 项目卡片 + 任务 + 实时事件`）
- L0 用 **pynng**，`ipc://` 与 `tcp://` 同一种 wire 协议，进程内进程外一套代码
- L1 继承 **Cordis** 的内核语义：`Context` 树、`effect`/disposer 逆序回收、服务注入、类型化事件
- L2 是真正新建的部分：**能力目录 · 租约 · 失败域 · append-only 事件流**
- 项目是卡片，Agent 是工人：随项目生、随项目死，另有管理推进与数据汇总角色
- 每个工人 Agent 是一个独立进程；危险动作走审批；放行规则由人定义，审计只读、不可改
- **系统助手是操作员代理**：通过对话下达的管理指令直接执行（含审批放行/拒绝、
  改配置、归档/删除项目），每次动作写入 `operator.action` 审计；工人仍受审批约束
- **每个 Agent 也能单独对话**：在「Agent」里点成员进入 `#agent/<id>`，用它的角色、
  项目工作区和工具直接干活；一个对话线程按 Agent 持久保存，流式回复与工具调用可见
- **自治闭环（默认关闭）**：`autonomy.0` 周期性自己巡检系统，把发现转成任务/派工，
  并在人预先划定的能力/风险/项目/配额围栏内代理审批；每一步写事件，可一键急停

> 设计与判断的完整推导见 [docs/vision.md](docs/vision.md)，
> 实现契约见 [docs/architecture.md](docs/architecture.md)，
> 自举/自改进操作手册见 [docs/self-hosting.md](docs/self-hosting.md)，
> 单元模型（sys/审批/LLM/工具/上下文/插件/skill）见 [docs/units-plan.md](docs/units-plan.md)。

---

## 快速开始

环境：Linux、Python ≥ 3.11、`pynng`（已安装 0.9.0 时无需其他依赖）。

```bash
# 1) 启动系统（默认 IPC；终端会打印带 ?token= 的登录 URL）
python3 -m stackflowos hub

# 2) 一键演示：自动建项目、派 Agent、真实写文件、跑自检
python3 -m stackflowos demo --until-done
#    不带 --until-done 时 hub 会保持运行，打开终端打印的登录 URL 即可看界面

# 3) 换 TCP 传输（同一套协议，地址从 ipc:// 变成 tcp://）
python3 -m stackflowos hub --transport tcp

# 4) 环境自检 / 查看正在运行的 hub
python3 -m stackflowos doctor
python3 -m stackflowos status --token "$SFO_WEB_TOKEN"
```

`demo --until-done` 会真的在 `.stackflowos/projects/<id>/workspace/` 里留下设计文档、
实现文件、测试报告和评审意见，并在终端打印任务终态与产物路径。演示项目目标是
"Markdown → HTML 命令行工具"，产出的 `src/*.py` 是可运行的真实程序
（`python3 src/t-3-*.py --selftest` 会通过），最后由 aggregator 写出项目简报。

演示会预置一组**项目范围内**的放行规则（只允许项目工作区内的读写和无害命令），
这是"人给系统定的规矩"，不是绕过审批；项目之外的写入仍然会弹审批。

---

## 界面

控制台是 **React 19 + [Astryx](https://github.com/meta/astryx) 设计系统** 的单页应用
（源码在 `webui/`，构建产物由 hub 直接托管）。首屏是**对话框**，右侧是**现场面板**
（项目进度 / 在岗 Agent / 实时事件），左侧导航按「工作区 / 平台 / 系统」三组打开九个屏：

| 屏幕 | 内容 |
|---|---|
| 对话 | 系统助手对话（**多话题**：新建 / 切换 / 重命名 / 归档 / 删除；流式回答、工具调用、快捷建议）+ 现场面板；高风险动作仍需人工审批 |
| 项目 | 项目列表（状态 / 进度 / 任务计数）；创建与**接入已有目录**；详情含任务看板、依赖图、Git 面板、健康检查、归档 / 永久删除（输入项目名二次确认） |
| Agent | 花名册（按项目分组、角色 / 状态过滤、派工、终止）；点成员进入**该 Agent 的独立对话**（角色工具 + 项目现场 + 流式工具卡片） |
| pi Agent | 按项目驱动本机 pi CLI（可选，默认关闭）：对话、工具调用、模型与会话；打开页面即拉起/续接该项目的 pi 进程；工具执行只写审计、不进审批（Posture A）；详见 [docs/team/pi.md](docs/team/pi.md) |
| 单元 | 按层（system / service / worker）的进程表：状态、能力、运行时、心跳；抽屉里看 descriptor、requires/wants 依赖图、最近事件与探测 / 重启 / 摘除 / 终止 |
| 审批 | 待审批队列（风险 / 范围 / 预览 / TTL）、**审批超时提示**（`timeouts` 横幅 + 超时 toast）、放行规则编辑器、已决定审计 |
| 事件 | 实时事件流：类型 / 项目 / 搜索过滤，暂停跟随，行内展开原始 JSON；默认隐藏巡检心跳（`autonomy.patrol.*`，可开关） |
| 自治 | 巡检发现、自主派工、代理审批理由；开关 / 模式 / 配额 / 能力白名单；一键巡检与急停 |
| 设置 | 常规 / 安全（会话撤销、轮换、登出）/ AI（用量、预算、路由、JSON 编辑）/ **助手**（步数、重复调用、Shell 白名单/超时/沙箱）/ 能力（Skills、Plugins、MCP） |

界面支持中文 / English、浅色 / 深色 / 跟随系统，以及窄屏单列布局；`#agent/<id>`、
`#/projects/<id>`、`#/pi/<project>` 等深链保持可用。放行规则编辑器在「审批」屏，
不在「设置」里。

### 前端构建

运行时不需要 Node：`python3 -m stackflowos hub` 直接托管
`stackflowos/webassets` 里的构建产物。只有改界面时才需要 Node（≥ 20）：

```bash
cd webui && npm install
npm run dev            # http://127.0.0.1:5180，/api 代理到 scripts/ui_mock.py
npm run typecheck      # tsc --noEmit
npm test               # 前端行为测试（node:test）
npm run build          # 类型检查 + 生产构建到 webui/dist
./scripts/build_webui.sh   # 类型检查 + 构建到 stackflowos/webassets（发布用）
```

设计系统版本、屏幕/字典/共享层契约见 [`webui/README.md`](webui/README.md)。

### 截图（真实运行中的 hub）

![对话与现场面板](docs/img/home.png)

| 审批口（风险 / 范围 / 预览 / TTL） | 项目详情（任务 / 依赖 / Git） |
|---|---|
| ![审批](docs/img/approvals.png) | ![项目](docs/img/project.png) |

| 单元（分层进程表 + 依赖图） | 自治（巡检 / 派工 / 代理审批） |
|---|---|
| ![单元](docs/img/units.png) | ![自治](docs/img/autonomy.png) |

| 手机宽度 | 设置 |
|---|---|
| ![移动端](docs/img/mobile.png) | ![设置](docs/img/settings.png) |

| 项目列表 | Agent 花名册 | 事件控制台 |
|---|---|---|
| ![项目列表](docs/img/projects.png) | ![Agent 花名册](docs/img/agents.png) | ![事件](docs/img/events.png) |

### 对话与多话题

首页「对话」不再只有一条线程：标题旁的**话题菜单**可以新建、切换、重命名、归档/恢复和删除
话题，旁边的「新话题」按钮一步新建。

- **一个话题一套上下文**：每个话题有自己的消息、滚动摘要和上下文 token 用量；切换话题不会
  把两个对话混在一起，顶部「现场」卡片的用量/轮数也跟着当前话题走。
- **互不串台**：每话题同时只跑一轮回复（同一话题再发返回 409，可点「停止」）；不同话题可以
  并行回复。SSE 的 `chat.delta` / `chat.step` / `chat.message` 都带 `thread_id`，后台话题的
  流不会出现在当前屏幕，切回去时结果已经在历史里。刷新、切换话题或另一标签页切换后，
  当前话题都会从服务端恢复。
- **草稿按话题保存**：在 A 话题打的字切到 B 再切回来仍在；忙时按 Enter 也不会丢。
- **归档与删除**：归档话题只读（输入框换成「恢复话题」），可在菜单「已归档」里回看；
  删除需确认，正在回复的话题要先停止；删除当前话题会自动切到最近的话题（只有一个时自动新建
  一个空话题）；把所有话题都归档后也会自动新建一个可写的空话题。新话题的第一条用户消息
  会自动成为标题（最多 28 字，含省略号），重命名后不再自动覆盖。
- **边界与容错**：`create_thread` 话题总数上限 100；归档/删除最后一个可写话题时自动
  补建的空话题不受该硬上限约束（反复归档兜底话题可超过 100，需清理归档话题才会回落）；
  每个话题保留最近 200 条消息，刷新时前端通过 `GET /api/chat?limit=200&thread_id=...` 拉取历史（界面按窗口
  「显示更早」渲染）。`chat.json` 损坏（截断/坏 JSON）时会被隔离为 `chat.json.corrupt-<ts>`
  并以新默认话题启动，坏 thread 行跳过；超过 4000 字的用户消息在模型 prompt 中只出现一次。
  前端启动时先加载 `/api/state` 快照再连接 SSE，避免把后台话题的 delta 回放串进当前气泡。
- **旧数据自动迁移**：原来的单线程 `.stackflowos/state/chat.json` 首次启动时变成
  「历史对话」话题，200 条消息与摘要原样保留；文件升级为 v2（`threads` + `active_thread_id`），
  不再写顶层 `messages`/`summary` 镜像，并用紧凑 JSON 持久化以控制体积；带旧镜像的 v2
  文件与 v1 文件都能被读取和迁移。
- **接口**：`GET/POST /api/chat/threads`、`POST /api/chat/threads/<id>/activate`、
  `PATCH/DELETE /api/chat/threads/<id>`（重命名、归档/恢复、删除）、
  `GET /api/chat?thread_id=&limit=`、`POST /api/chat`、`POST /api/chat/cancel`；
  `/api/state` 增加 `chat_threads` 与 `chat_active_thread_id`。

### Agent 对话

导航里的「Agent」每一行都是入口：点进去是这个 Agent 的独立对话与现场。

- **用它的身份工作**：system prompt 是该角色的职责与工具集，工具在项目 workspace 内执行；
  文件/命令/任务动作仍走同一套能力审批，审批提醒会直接出现在对话上方。
- **有现场**：右侧同时显示项目进度、当前任务、任务列表、最近活动、Agent 元数据与工作区。
- **是会话，不是回放**：每个 Agent 一个线程，持久化在
  `.stackflowos/state/agent-chat/<agent_id>.json`；SSE 流式回复、工具调用状态、
  「停止本轮」和「清空对话」都实时生效。`#agent/<id>` 可直接深链。
- **已结束的 Agent 也能继续对话**：线程属于 Agent 记录；进程退出不会丢掉对话，
  继续对话会以同一角色身份工作（动作仍受审批约束）。
- 一次只跑一轮：同一 Agent 的并发消息返回 409；停止本轮会把它自己创建的待审批请求一并拒绝。
- **实现边界**：对话轮在 hub 内以该 Agent 身份运行，不会复活它已退出的 worker 进程；
  角色工具、workspace 限制、审批 owner 与审计和 worker 保持一致。

![Agent 对话（桌面）](docs/img/agent-chat.png)

![Agent 对话（手机）](docs/img/agent-chat-mobile.png)

### pi Agent（操作员终端，可选）

「pi Agent」屏把本机 pi CLI 接进控制台：`#/pi` 选项目，
`#/pi/<project>` 进入该项目的 pi 会话（模型 / 压缩 / 刷新 / 结束进程、对话流、工具卡片与现场面板）。
它默认关闭（`pi.enabled=false`），需要本机有 pi CLI 与 Node ≥ 22.19；配置与协议见
[docs/team/pi.md](docs/team/pi.md)。

- **一个项目一个进程**：以项目 workspace 为 cwd 运行 `pi --mode rpc`，会话文件落在
  `<state>/pi/<project_id>/`；进程被回收或 hub 重启后会续接最近的会话；空闲回收
  （`pi.session_ttl_s`）与并发上限（`pi.max_processes`）由配置控制。
- **首屏会拉起进程**：打开 pi 屏时前端请求 `GET /api/pi/state` 做握手；这是**有意设计**——
  首屏就能看到该项目的 pi 进程与 PID，而不是先显示一个假离线状态。
- **姿态 A（只审计、不进审批）**：pi 自己的工具在工作区里直接执行，不经过 `approval.0`；
  写路由（命令 / UI 应答 / 停止）只允许 operator，工具执行会写持久审计事件
  （`pi.tool.start` / `pi.tool.end` 等），事后可查。
- **生命周期**：归档、删除或标记完成项目时会停止该项目的 pi 进程；`POST /api/pi/stop`
  可手动停止。pi 会话文件与 `agent-context.db` 都进入 `sfo backup`（见运维一节）。

---

## 架构

```
┌──────────────────────────────────────────────────────────────┐
│ 对话 + 工作面板（Web / SSE / React 19 + Astryx，预构建资源）    │
├──────────────────────────────────────────────────────────────┤
│ L2 sys 单元                                                   │
│   能力目录  Registry · 租约 Lease · 失败域 Failure             │
│   调度 Scheduler · 事件流 EventLog · 项目/任务 · 权限审批       │
├──────────────────────────────────────────────────────────────┤
│ L1 内核 Context 树 / effect / 服务注入 / 事件语义（Cordis 风格）│
├──────────────────────────────────────────────────────────────┤
│ L0 pynng 传输 REQ/REP（控制面）+ PUB/SUB（事件面）             │
│   地址：ipc://<run>/<work_id>.rpc.sock | tcp://host:port      │
└──────────────────────────────────────────────────────────────┘
```

进程拓扑：

```
hub 进程（sys.0）
 ├─ pynng REP  : 所有单元的 RPC（allocate/register/heartbeat/lease/approval/...）
 ├─ pynng SUB  : 聚合所有单元的事件
 └─ Web/SSE    : 浏览器

worker 进程（coder.3 / lead.2 / reviewer.7 ...）
 ├─ 自己的 REP : 接收 hub 的 unit.pause/resume/kill/status
 ├─ 自己的 PUB : 把事件发给 hub 的 SUB
 └─ 本地执行工具: 读写项目工作区、跑命令；动作前向 sys 申请能力
```

**为什么一个 Agent 一个进程？** 因为"进程"是真实世界里的隔离、生命周期与
资源归属单位。worker 崩了是失败域问题，不是异常处理问题；项目归档时杀进程，
比"把状态标记成归档"更接近一个系统该有的行为。

### IPC 与 TCP 是同一件事

`pynng` 的 NNG 协议在两种 transport 上是同一套消息语义。切换只改配置：

```python
transport.mode = "ipc"   # ipc://<state>/run/<work_id>.rpc.sock
transport.mode = "tcp"   # tcp://127.0.0.1:<port>（远程监听需 transport.allow_remote=true）
```

IPC 的 socket 路径受 `sockaddr_un`（约 100 字节）限制；状态目录过深时，hub 会自动把 socket
放到 `<tmp>/sfo-<hash>`，`stackflowos doctor` 会给出警告。

单元启动时向 sys 要地址（`unit.addresses`），然后绑定自己的 REP/PUB。
换设备时，把 hub 的 `sys_rpc` 换成 `tcp://<host>:<port>` 即可让那台设备上的
worker 接进来——语义上它就是同一台机器上的另一个进程。远程监听默认关闭：
`transport.host` 必须是 loopback，要绑定具体网卡/通配地址需显式
`transport.allow_remote = true`（详见下方「配置」）。

---

## 核心概念

### 单元（Unit）

一个可寻址的运行实例，`work_id = <kind>.<n>`，等价于 PID：

- `sys.0`：内核 + sys 单元
- `lead.2`：项目主理人，与项目同生灭
- `coder.3`：任务工人，任务结束即退出
- `agg.1`：数据汇总，周期性更新项目 brief

单元注册时声明**能力**（不是"我装了什么"，而是"我现在能承诺什么"），
心跳超时后进入 suspect → offline，由失败域决定重启、降级还是隔离。

### 租约（Lease）

```python
lease = {
  "resource": "project:p-1:lead",   # 或 unit:coder.3 / file:<abs> / cap:<name>
  "holder": "lead.2",
  "ttl_s": 300, "renewable": True, "preemptible": False,
}
```

同一资源同时只有一个持有者；冲突返回持有者信息，可抢占资源按优先级抢占。
到期自动释放并广播 `lease.expired`。**没有租约，AI 不敢接长任务**——
"我占着这块资源到什么时候"必须能被回答。

每个 unit 注册时会自动持有 `unit:<work_id>` 的身份租约，心跳续期、退出或失联时
由失败域释放；它让"进程占着这个地址到什么时候"成为可查询事实，也直接显示在
状态栏的租约计数里。

### 失败域（Failure Domain）

单位死亡不是"一个报错"，是一组后果：

1. 释放它持有的全部租约；
2. 发送 `unit.offline` / `failure.detected`；
3. 按 kind 的策略重启（有预算、有窗口，不允许无限重启）；
4. 超预算 → 隔离（quarantined），项目标记 degraded；
5. 它名下的任务回到 `todo`，让主理人重新派工。

### 事件流（Event Log）

append-only JSONL（`<state>/events/events.jsonl`），全局单调 `seq`，
支持 `since(seq)` 增量与按 **agent / source / type / 时间窗** 回放
（`sfo events --agent agent-coder-1 --since-ts ...`，API `GET /api/events?agent_id=...`，
`event.query`——Agent 工具与系统助手工具同口径）；`event.query` 未给有效 `seq` 或正
时间边界时返回最近 N 条，而不是最旧的 N 条；`since>0` 仍按增量。UI 的 SSE 断线后按
`lastSeq` 续传。
聊天、审批、任务、Agent 的一生都在同一条流里——审计不是另一张表。

### 已有目录 → 项目

项目有两种工作区：

- **系统工作区**：新建项目时由系统分配 `<state>/projects/<id>/workspace`；
- **接入已有目录**：在项目页「接入已有目录」，或对话里说
  「打开 /home/you/project 这个项目」。系统只登记路径，不复制、不移动、不删除。
  默认 **只读**（Agent 可读/列，写文件和 shell 被拒绝）；勾选“允许 Agent 写入”
  （或在对话里说“把 StackFlowOS 改成可写”）才切到可写，写操作仍走能力审批；
  项目详情可随时切回只读。删除项目只删登记记录，外部目录永远保留。
  系统**不会**隐式向已有目录写骨架；缺 `brief.md`/`tasks/` 等骨架时健康检查标 `warn`
  （不阻塞就绪），也不会建议对已有目录运行 `sfo project scaffold`。

### 项目入住（Agent Onboarding）

Agent 进入空 workspace 时最缺的不是功能，是信号。新建项目时写入：

- **门牌** `brief.md`：项目 id/目标/workspace/目录约定/审批边界/自检命令；
- **固定骨架**：`tasks/`（中间产物）、`artifacts/`（交付物）、`logs/`（执行记录）、
  `tmp/`（草稿）；
- **种子任务**「入职自检」：读 brief → `project.health` → 写 artifact → 登记 → review，
  让空项目也能完成一次完整闭环；
- **记忆初值**：goal / workspace / layout / conventions / glossary，Agent 不再从零猜；
- **一条自检入口**：`project.health` / `sfo project health <id>` /
  `GET /api/projects/{id}/healthcheck`，逐项检查 scope、workspace、骨架、看板、
  记忆、读预授权与审计，失败项带 `fix`；接入已有目录时缺骨架是 `warn`，
  `agents.active` 只把仍在阻塞开放任务的 `blocked` Agent 当作告警。

读类动作（`fs.read/fs.list/task.list/project.get/memory.list/project.health`）默认低风险
自动放行；写/执行/网络保持人审。完整契约见 [`docs/onboarding.md`](docs/onboarding.md)。

### 权限（Capability → Risk → Policy → Approval → Grant → Audit）

能力不是布尔开关，带范围和风险：

| 能力 | 风险 | 范围 |
|---|---|---|
| `fs.read` / `fs.list` | low | path |
| `fs.write` | medium | path（项目工作区外升 high） |
| `fs.delete` | high | path |
| `shell.exec` | high | cwd + command（危险模式始终 high） |
| `net.fetch` | medium | url |
| `agent.spawn` | medium | project + role |
| `capability.call` | low | name（元能力；目标能力仍由 hub 侧强制审批） |
| `unit.control` / `sys.config` | high | work_id / section |

判定顺序：**deny 优先 → 允许规则（risk_max 且范围匹配）→ 默认策略**
（low 可自动放行，medium/high 默认询问）。

**权限在哪看**（只读展示，与策略引擎同口径，不改变判定）：

- Agent 对话页侧栏「权限」卡：该角色工具里哪些默认自动放行、哪些仍需人工审批、
  只读项目下哪些工具会被直接拒绝，项目可写/只读，以及本 Agent 的待审批数与跳转；
- 「派工」弹窗选中角色后显示动作摘要（读/写/删/执行/联网/派工等），并随所选项目的
  读写模式更新提示——只读项目的写与 shell 会直接拒绝，不会进入审批；
- 项目详情「Agent 权限」区块：工作区访问模式、安全默认值、生效的放行/拒绝规则摘要、
  仍需人工审批的能力；`attached-ro` 明确说明写/shell 在执行器就被拒；
- `GET /api/permissions?project_id=&agent_id=` 返回同一份只读视图（登录可读，viewer
  可读；不含密钥与审批完整预览；规则只标注相关性，实时判定仍由 `PolicyEngine` 执行）。
  该视图按项目/角色/规则范围做启发式汇总（含通配规则计数与脱敏后的规则 scope），
  是「看得懂」的展示而非策略求解器；边界见 [docs/known-limitations.md](docs/known-limitations.md)。

审批口就是手机 App 的权限弹窗：

- **允许一次**：一次性 grant，用完即失效
- **允许 1 小时**：session grant，按角色泛化（`agent-coder-3` → `agent-coder-*`），
  读写类限定在项目工作区、`shell.exec` 仍精确到该命令、网络按域名；危险能力（删除/终止等）保持精确
- **总是允许**：落成一条同样泛化的规则，可在「审批 → 放行规则」里查看和删除
- 放行后，同一批还在排队的同类请求会自动通过（`approval.auto`）；新增/修改规则也会立即生效于排队请求
- **拒绝**：动作失败，Agent 收到 `DENIED`
- 没人处理时到期自动拒绝（fail closed）；每次超时都写 `approval.timeout` 事件（默认进入
  webhook 通知事件列表），`GET /api/approvals` 额外返回最近超时队列 `timeouts`，
  审批屏顶部据此显示超时横幅，并在收到超时 SSE 时弹 toast
- 放行规则可限定 principal（`coder.*`）、路径前缀、命令正则、域名、项目、风险上限

Agent 终态分两种，UI 和事件流分开显示：

- `blocked`：缺前置条件/到预算上限（无 project scope、workspace 缺失、任务不存在或
  已被认领、max_steps、任务超时、工具次数上限、连续失败）；补条件即可重派；
- `failed`：执行期真的出错（异常、LLM/工具崩溃）；需要查 bug。

两者都带非空 `error` 和机器可读 `error_code`（如 `WORKSPACE_MISSING`、
`MAX_STEPS`、`AGENT_CRASH`）。派工现在强制要求项目 scope 与可用 workspace。

**任务认领与重派**：`claim` 只接受 `todo` 任务（`doing` 进行中不可抢占；`blocked`
保留失败者的 `assignee` 与 `error` 供审计）。任务回到 `todo`（reviewer 打回、lead
执行 `task.update {"status":"todo"}`、离线/被杀/超时回收）时自动释放认领：`assignee`、
`started_at`、`finished_at`、`error` 清空，除非同一个 patch 显式给出 `assignee` 或
`error`。因此 `blocked` 任务重派时由 lead 先置回 `todo` 再派工；直接派新 worker 时
runner 也会先 `blocked → todo` 再认领。历史遗留的 `todo + 旧 assignee` 脏数据由新
worker 认领时直接接管，不再连锁 `CLAIM_CONFLICT`。`done` 是终态，返工请新建任务。

**主管重拉**：原 lead 已退出/失联时（历史 roster 记录保持 `failed`/`dead`），operator
可直接 `POST /api/agents {"role":"lead","project_id":"<id>"}` 拉起新 lead：新 worker
获得新的 agent 记录与 unit id，不会复用历史记录；注册成功后清除项目 `degraded`。
hub 启动时会把上一个进程遗留的非终态 roster（`spawning/idle/working/waiting`）标为
`dead`（`STALE_ROSTER`），并把其 `doing/review` 任务放回 `todo` 释放认领。

执行模型是**能力委托**：worker 在本地执行，sys 授权并审计。这对应内核给进程发 fd；
已知限制是 worker 本身可信（见"边界"）。

**操作员助手**：对话框里的「系统助手」是人的代理，拥有系统管理权限——项目/任务/
Agent/单元/审批/规则/配置/租约/项目文件都能直接操作，不弹审批。它还有一个**受限的
`shell.exec`**：以操作员权限在仓库根/状态目录内运行白名单单条命令（默认 120s，受
`security.shell_max_timeout_s` 上限约束；超时或停止本轮会杀掉进程组；stdout/stderr
各自封顶；子进程环境剔除密钥类变量；每次调用写 `operator.action` 审计并在
`<repo>/logs/operator/` 留日志）。这个 shell **不走审批队列**，命令输出会回灌给模型；
它的权限边界与残余风险见 [docs/known-limitations.md](docs/known-limitations.md)。
工人 Agent 不共享这个特权，仍走审批。

### 自治闭环（巡检 / 派工 / 代理审批）

系统里常驻一个 `autonomy.0` 单元。打开后它做三件事，形成一个闭环：

1. **巡检**：周期收集 health/单元/项目/任务/Agent/审批/租约/事件，用一组只读检查
   产出 findings（任务闲置、审批积压、单元失联、失败突发、项目未入住……）；
   只对新出现的问题写 `autonomy.finding`，不刷屏。
2. **派工**：带 `DispatchHint` 的 finding 在配额与冷却内变成任务 / 工人——
   空项目拉 lead，闲置 todo 任务拉对应角色；同 fingerprint 不重复、同任务不重派。
3. **代理审批**：在**人预先划定的围栏**内（能力白名单、风险上限、项目/角色过滤、
   路径必须在 workspace、每小时上限、人类否决冷却）以 `autonomy:guardian` 身份
   逐条放行 pending 审批，写 `approval.decided` + `autonomy.approval`。
   删除文件、杀进程、改配置/规则、项目管理**永远**需要人。

```json
{"autonomy": {"enabled": true, "dispatch_mode": "agents",
              "approve_mode": "enforce", "approve_risk_max": "medium",
              "approve_capabilities": ["fs.write", "agent.spawn"]}}
```

三个开关互相独立：`enabled` 是总闸，`dispatch_mode=off|tasks|agents`，
`approve_mode=off|observe|enforce`。**默认全关**；建议先 `observe` 看它"会怎么批"，
再打开 `enforce`。`shell.exec` 默认不自动放行，需要人写下命令正则白名单并显式
`approve_shell=true`；`net.fetch` 需要域名白名单。

GUI 的「自治」应用显示 findings、派工记录、每条审批理由，并提供开关/模式/配额/
能力白名单；`sfo autonomy status|patrol|set` 是同一控制面的 CLI；
`POST /api/autonomy/patrol` 可立即巡一轮，`PATCH /api/autonomy/policy` 改策略。
巡检的失败聚合读取 supervisor 历史 roster（含终态 `blocked/failed`），由
`agents.roster_retention_days`（默认 7 天，0 禁用）控制保留期；健康检查的
`agents.active` 只把仍在阻塞开放任务的 `blocked` Agent 算作告警。完整检查表、围栏与
残余风险见 [docs/autonomy.md](docs/autonomy.md)。

![自治应用（真实运行：巡检发现、自主派工、代理审批）](docs/img/autonomy-live.png)

### Agent 角色

| 角色 | 生命周期 | 职责 |
|---|---|---|
| `lead` | 随项目 | 拆解目标、建任务、派工、推进、汇总 |
| `architect` / `coder` / `tester` / `reviewer` / `researcher` | 随任务 | 设计 / 实现 / 测试 / 评审 / 调研 |
| `aggregator` | 项目内周期（默认 240s / demo 收尾时一次） | 读事件与任务，更新项目 brief |
| `assistant` | hub 常驻 | 对话框里的系统助手（operator 工具目录 + 受限 `shell.exec`） |

工人 Agent 的工具调用一律经过 `ToolExecutor`：
路径必须落在项目工作区、shell 有 cwd 限制与超时、敏感环境变量被剔除、
输出截断并留档，每次调用前后都发事件；系统助手走 operator 工具目录，每次调用写
`operator.action` 审计。

### 能力、技能、插件与 MCP

系统把「运行体」和「目录条目」分开：

- **能力目录**：`GET /api/capabilities?type=tool|skill|plugin|mcp_tool` 汇总
  `tool.0`、`skill.0`、`plugin.*`、`mcp.*` 提供的条目；`available` 由 provider
  单元状态实时推导，不会出现「提供者挂了但工具还显示可用」。
- **Skill**：`skills.dirs`（默认 `<state>/skills`）下每个含 `SKILL.md` 或
  `skill.json` 的目录是一个 skill；支持 manifest 校验、版本、全局/项目级启用、
  按 trigger/角色/项目注入 Agent system prompt。`GET /api/skills` +
  `POST /api/skills/{id}/enable|disable`。
- **Plugin**：`plugins.dirs` 下的 `stackflow.plugin.json` 经校验后以受信
  in-process 方式 apply 到 Cordis Context，贡献工具/skill，dispose 时自动注销；
  `plugin.<id>` 是独立单元，`POST /api/plugins/{id}/load|unload` 热插拔。
  示例：`examples/plugins/hello`。
- **MCP**：`mcp.servers[]` 配 stdio JSON-RPC server；initialize/分页 tools/list/
  tools/call、超时、崩溃重连；每个 server 登记 `mcp.<name>` 单元，工具进入能力
  目录，调用走审批/审计。`GET /api/mcp/servers`、`POST /api/mcp/call`。
- **pi Agent（可选扩展）**：`pi.enabled=true` 时登记 `pi.0` 服务单元，按项目管理
  `pi --mode rpc` 子进程；它是操作员终端不是工人，不进入能力目录，工具执行只审计。
- **单元控制**：`/api/units/{id}` 给出描述符、requires/wants 依赖图与最近状态
  事件；`probe/restart/disable/enable/drain` 只接受描述符声明的动作；状态变化写
  `unit.state_changed`。服务单元仍是 hub 进程内逻辑单元（不伪造 pid/地址），
  真正拆进程见 `docs/units-plan.md` 阶段 3。

---

## 配置

优先级：内置默认 < `<repo>/.stackflowos/config.json` < 环境变量。

常用项：

```json
{
  "transport": { "mode": "ipc", "host": "127.0.0.1", "allow_remote": false,
                 "advertise_host": null,
                 "port_pool_start": 17820, "port_pool_end": 17899 },
  "web": { "host": "127.0.0.1", "port": 17800, "allow_remote": false,
           "tls_cert": "", "tls_key": "", "tls_min_version": "TLSv1.2",
           "launch_token_single_use": true, "session_max": 32,
           "users": [] },
  "security": { "auto_allow_low": true, "medium_default": "ask",
                "high_default": "ask", "approval_ttl_s": 300,
                "grant_ttl_s": 3600, "allow_shell": true,
                "shell_timeout_s": 60, "shell_max_timeout_s": 600,
                "sandbox": "off", "sandbox_allow_network": false,
                "workspace_git": false, "audit_redact": true,
                "net_pin_dns": true },
  "operator": { "max_tool_steps": 12, "repeat_call_limit": 1,
                "shell_commands": ["git", "python3", "pytest", "ls", "cat",
                                   "grep", "find", "wc", "head", "tail", "sed",
                                   "pwd", "rm"],
                "shell_timeout_s": 120, "shell_max_output_bytes": 65536,
                "max_tool_result_chars": 65536 },
  "llm": { "provider": "mock", "base_url": "", "model": "", "api_key": "",
           "stream": true, "rpm": 0, "tpm": 0, "max_concurrency": 8,
           "max_context_tokens": 128000, "project_token_budget": 0,
           "routes": [], "fallback": [] },
  "agents": { "heartbeat_s": 2.0, "offline_after_s": 8.0, "max_workers": 6,
              "max_steps": 32,
              "task_timeout_s": 1800, "max_tool_calls_per_task": 200,
              "queue_max": 64, "config_reload_s": 10,
              "context_backend": "sqlite", "context_max_tokens": 20000,
              "context_compact_at": 0.75, "context_keep_tail": 6,
              "roster_retention_days": 7.0 },
  "pi": { "enabled": false, "command": [], "node": "node", "args": [],
          "provider": "", "model": "", "session_ttl_s": 1800,
          "max_processes": 4, "startup_timeout_s": 20,
          "command_timeout_s": 120, "env": {} },
  "autonomy": { "enabled": false, "interval_s": 120,
                "dispatch_mode": "off", "approve_mode": "off",
                "approve_risk_max": "medium",
                "approve_capabilities": ["fs.write", "agent.spawn"] },
  "skills": { "dirs": ["skills"], "enabled": [], "inject_max_chars": 8000 },
  "plugins": { "dirs": ["plugins"], "enabled": [] },
  "mcp": { "servers": [], "call_timeout_s": 30 },
  "observability": { "metrics_enabled": true, "webhooks": [],
                     "notify_events": ["approval.requested", "approval.expired",
                                       "approval.timeout", "failure.detected",
                                       "agent.failed", "sys.booted",
                                       "sys.shutdown"],
                     "notify_timeout_s": 5.0,
                     "log_rotate_bytes": 33554432, "log_rotate_keep": 5,
                     "backup_keep": 7 },
  "storage": { "backend": "json", "eventlog_rotate_bytes": 67108864,
               "eventlog_rotate_keep": 5, "tmp_keep_days": 7.0 },
  "cluster": { "discovery": "off", "standby": false,
               "lease_fencing": true }
}
```

助手（`operator`）默认单轮最多 12 步工具调用（`0` = 不限制，改用 1 小时墙钟兜底）、
重复调用容忍 1 次、Shell 默认 120s 且只允许白名单可执行文件；`operator.shell_commands`
不能为空，`shell_max_output_bytes` 上限 16MB，`max_tool_result_chars` 上限 1MB。`pi`
默认关闭，`pi.env` 用于给 pi 子进程传 provider key 等（公开配置里按密钥字段脱敏）。
`agents.roster_retention_days` 与 `storage.tmp_keep_days` 设为 `0` 可禁用对应清理。

`web.host` / `transport.host` 默认 loopback。代码层拒绝 `0.0.0.0`、`::`、`*`、空值
以及任何非 loopback 地址，除非该段显式开启 `allow_remote`（hub 的 `--allow-remote`
只放宽 `web`，RPC 监听用 `transport.allow_remote`）。两者互不放行：打开
`web.allow_remote` 不会让 `transport.host` 变成 `0.0.0.0`，反之亦然。
`web.tls_cert` / `web.tls_key` 同时给出时控制台直接以 HTTPS 监听（cookie 自动
`Secure`），远程访问不再依赖 SSH 隧道/反代；非 loopback 且未配 TLS 会在启动日志和
`server.security_notes` 里明确告警。`web.users` 可配置 `token_sha256` + `operator|viewer`
多账号；viewer 只读。

环境变量：`SFO_ROOT`、`SFO_STATE_DIR`、`SFO_WEB_PORT`、`SFO_TRANSPORT_MODE`、
`SFO_LLM_PROVIDER`、`SFO_LLM_BASE_URL`、`SFO_LLM_MODEL`、`SFO_LLM_API_KEY`、
`SFO_STORAGE_BACKEND`、`SFO_STORAGE_SQLITE_PATH`、`SFO_EVENTLOG_ROTATE_BYTES`、
`SFO_EVENTLOG_ROTATE_KEEP`、`SFO_LEASE_FENCING`、`SFO_LEASE_FENCING_PATH`、
`SFO_LEASE_CLOCK_SKEW_S`、`SFO_NODE_ID`。

所有运行期数据都在 `<repo>/.stackflowos/`（已被 `.gitignore` 忽略）：
`config.json`、`events/`、`logs/`、`projects/<id>/workspace/`、`state/`、`backups/`、
`run/`、`tmp/`、`pi/` 与 `agent-context.db`（SQLite 上下文库）；例外是系统助手的
`shell.exec` 日志写在仓库根 `logs/operator/`（同样被 `.gitignore` 忽略，且不进备份）。

---

## 接入真实模型

默认 `llm.provider = mock`：完全离线、确定性，演示和测试用它。
要接 OpenAI 兼容端点，在「设置 → AI」里改（或写配置）：

```json
{ "llm": { "provider": "openai", "base_url": "http://127.0.0.1:11434/v1",
           "model": "qwen2.5:7b", "api_key": "" } }
```

保存后**立即生效**：hub 会重建 chat provider，下一次对话就使用新模型，不需要重启。
`base_url` 可以写 `http://host:port` 或 `http://host:port/v1`，客户端会依次尝试
`/v1/chat/completions`、`/chat/completions`、`/api/chat/completions`；设置页的
「测试连接」会发一个最小请求并显示耗时/错误。`max_tokens` 会原样发送，不再被系统裁剪；上限由模型端点决定，
填错时「测试连接」会显示端点的具体错误。

除了 OpenAI 兼容端点，也支持原生 **Anthropic**（`/v1/messages`）与 **Gemini**
（`generateContent`）；`llm.routes` 可以按角色配不同模型，`llm.fallback` 是降级链：

```json
{ "llm": { "provider": "openai", "base_url": "...", "model": "primary",
  "routes": [{"role": "coder", "provider": "anthropic", "model": "claude-...",
              "api_key": "***"}],
  "fallback": [{"provider": "mock"}] } }
```

原生 tool calling 已接入三家 provider（无法原生调用时回退 JSON 协议）。
回复默认流式（`llm.stream=true`），SSE 上以 ephemeral `chat.delta` /
`agent.chat.delta` 增量渲染。token/成本按项目/角色/provider/model 聚合到
`state/llm_usage.json`；`llm.rpm/tpm/max_concurrency/project_token_budget` 在 hub
侧限流/预算，429/5xx 有熔断。配置补丁会重建 provider；运行中的 worker 通过
`unit.configure` 热更新限制与模型（api_key 不下发）。模型只影响"怎么想"，
不影响"能不能动"——工具调用仍走审批。

---

## 安全模型（本轮更新）

- **Web**：TLS 监听（可选）、单次 launch token、`sfo url` control socket（同 uid、
  0600）、HttpOnly/SameSite cookie、Host/Origin/CSRF 准入、CSP/安全头；
  服务端会话表支持列表/轮换/撤销/登出，`operator|viewer` 角色。
- **执行**：`security.sandbox=landlock|bwrap|auto` 时 shell 在子进程里应用沙箱
  （Landlock 写白名单 + ABI≥4 deny TCP；bwrap 需非特权 userns，失败会诚实降级）；
  worker 进程启动时也按同一白名单收窄写入；系统助手的 `shell.exec` 也走同一包装。
  默认 `off`，按需开启。
- **网络**：`net.fetch` 默认解析一次后固定 IP 连接（DNS rebinding TOCTOU），
  逐跳重定向重新校验；`security.net_pin_dns=false` 是逃生门。
- **审批/审计**：审批 fail-closed；`operator._audit` 的 result/error 统一脱敏与
  截断；租约带 fencing token 与 project 作用域校验。
- **操作员助手与 pi**：系统助手的 `shell.exec` 和 pi 的工具执行都**不进审批队列**，
  分别以 `operator.action` 与 `pi.tool.*` 审计；前者受白名单/超时/输出上限/环境变量
  剔除约束但模型能看到原始 stdout，后者是操作员终端姿态（Posture A）。这两项是
  有意的信任选择，完整边界见 [docs/known-limitations.md](docs/known-limitations.md)。

---

## 运维与监控

```bash
sfo url                       # 铸造一次性登录 URL（control socket）
sfo backup                    # <state>/backups/*.tar.gz（manifest+sha256）
sfo backup-status             # 备份数量/最近备份/保留策略
sfo restore <archive>         # 安全解包；非空目标需 --force，会先自动备份
sfo export-events --format csv --since 100
sfo storage-migrate --dry-run # JSON → SQLite（WAL）迁移预演
sfo hub --standby             # 同状态目录冷备（进程级 failover，非 Raft）
```

Prometheus 抓取 `GET /api/metrics`（Bearer token；文本格式），覆盖单元/Agent/审批/
租约/LLM token+cost/SSE。`observability.webhooks` 默认订阅 `approval.requested`、
`approval.expired`、`approval.timeout`、`failure.detected`、`agent.failed`、
`sys.booted`、`sys.shutdown`（可配 `notify_events` / 每 sink `events`）；`GET /api/health` 汇总
eventlog/leases/extensions 健康。事件流按大小 gzip 轮转（默认 64MB/保留 5 份），
跨归档 `since` 查询自动回放；`storage.backend=sqlite` 可把 eventlog/memory/counters
放进单库（projects/tasks 仍 JSON）。设备发现可开 `cluster.discovery=mdns`。

**备份覆盖**：`sfo backup` 打包 `config.json`（默认 secret 字段脱敏为 `***`，
`--include-secrets` 才原样）、`state/`、`projects/`、`events/`、`agent-context.db`
（含 `-wal`/`-shm`）与 `pi/`；明确排除 `run/`、`tmp/`、`logs/`、`backups/`。
备份是**运行中逐文件拷贝，不是一致性快照**；仓库根 `logs/operator/` 也不在归档内。
`deploy/` 附带每日 `stackflowos-backup.timer`（`Persistent=true`），见
[deploy/README.md](deploy/README.md)。

**运行态行为**：正常退出的 worker 会被 supervisor 回收（无 zombie/fd 泄漏）；对话
「停止」会杀掉本轮 operator shell 的整个进程组；历史终态 Agent 按
`agents.roster_retention_days`（默认 7 天）清理，`<state>/tmp` 按
`storage.tmp_keep_days`（默认 7 天）清理；归档/删除/完成项目会停止该项目的 pi
进程与 worker；审批超时写 `approval.timeout` 事件并默认进通知。详见
`docs/operations.md`。

---

## 命令

```
stackflowos hub      [--transport ipc|tcp] [--host 127.0.0.1] [--allow-remote] [--port 17800]
                     [--tls-cert PEM --tls-key PEM] [--standby] [--no-web]
stackflowos demo     [--until-done] [--timeout 240] [--goal ...]
stackflowos doctor
stackflowos project health <id> [--json]     # 入住自检（离线只读）
stackflowos project scaffold <id>            # 只补 workspace 骨架（已有目录接入项目勿随意运行）
stackflowos events [--project P] [--agent ID] [--source S] [--types T]
                   [--since-ts MS] [--until-ts MS] [--limit N] [--json]
stackflowos status   [--url https://127.0.0.1:17800] [--token <launch token>]
stackflowos autonomy status|patrol [--dry-run]|set   # 自治闭环控制面（HTTP）
stackflowos url      [--status] [--json]        # control socket 铸造登录 URL
stackflowos backup [--dest DIR] [--keep N] [--include-secrets]
stackflowos restore ARCHIVE [--force]
stackflowos export-events [--format jsonl|csv] [--since N] [--until N]
                          [--types T] [--project P] [--out FILE]
stackflowos backup-status
stackflowos storage-migrate [--dry-run] [--include-projects] [--sqlite-path PATH]
stackflowos attach   --sys tcp://<hub>:17820 --role coder --project p-1
stackflowos worker   （内部：由 supervisor 拉起）
```

Web 控制台默认要求认证：`stackflowos hub` 在 TTY 上打印本次进程的登录 URL
（`http://127.0.0.1:17800/?token=...`），token 只存在内存、不写日志也不落盘；
非 TTY 部署可显式设置 `SFO_WEB_TOKEN`，再用 `stackflowos status --token` 或
`Authorization: Bearer` 访问。`/api/*` 一律需要认证；systemd / 监控探活用匿名
的 `/healthz`（只返回 `status`/`transport`，不含项目数据，仍过 Host/Origin 准入），
这样重启和探活都不依赖进程级 token，systemd 部署见 `docs/operations.md` §5。
静态资源仍需通过 Host/Origin 准入，所有响应带 CSP / `X-Frame-Options` 等安全头；
跨站写请求会被 403/415 拒绝。

`attach` 让一台设备/一个终端手动接入运行中的 hub：向 hub 申请一个 unit 地址，
在本机起一个 worker 进程；它是 supervisor 内部拉起工人的同一条路径。

---

## 测试

```bash
./scripts/test-report.sh          # 推荐：汇总 passed/skipped（按原因分组）
.venv/bin/python -m pytest -q     # 直接跑后端全量
cd webui && npm test              # 前端行为测试（node:test）
```

当前 pytest 全量约 **1700 用例**（unittest 风格，由 pytest 运行）；2026-12-17 修复轮
之后的精确 passed/skipped 结果见 [`docs/worklog.md`](docs/worklog.md) 当日记录与
`scripts/test-report.sh` 输出。`scripts/test-report.sh` 的解释器顺序是
`$SFO_PYTHON` → `.venv/bin/python` → `/tmp/sfo-venv/bin/python` → `python3`。
依赖环境（Landlock、`SFO_TEST_MDNS=1`、`pyzmq`、openssl、IPv6、git 等）的用例不足时
会明确 skip 而不是假通过，清单见 [docs/known-limitations.md](docs/known-limitations.md)。

- 内核：effect 逆序、插件卸载、waterfall 否决、serial/bail
- 传输：ipc/tcp RPC、错误映射、并发、pub/sub、异常帧
- L2：租约冲突/过期/抢占、心跳状态机、失败域重启预算、事件重放
- 权限：风险升级、deny 优先、规则过期、审批一次/会话/永久、fail closed、权限视图
- 项目/Agent：状态机、认领冲突、工具审批、路径逃逸、进程管理
- 对话/运行态：多话题边界与迁移、审批超时、operator shell、pi 生命周期、备份覆盖
- 集成：真实 hub + 多 worker（ipc 与 tcp），端到端完成任务并检查产物

---

## 边界与已知限制（诚实清单）

> 每条的代码证据、影响、缓解和是否计划内见
> [docs/known-limitations.md](docs/known-limitations.md)。本节是摘要，两者冲突时以
> `known-limitations.md` 和代码为准。

1. **单 hub（有冷备，无强一致）。** `cluster.standby` 是同状态目录第二进程，
   活动 hub 退出后接管；没有 quorum/复制/分片，切换期间短暂不可用。
2. **worker/操作员助手仍是同一 OS 用户。** 工具在 worker 本地执行；hub 侧审批/路径/项目范围
   强制，`security.sandbox` 开启后 worker 写入被 Landlock 收窄到 workspace/tmp/logs，
   但同 uid 进程仍可读状态、发信号、读写 `.stackflowos`（OS 用户边界）。
   接不可信设备/多租户仍需独立 uid 或容器（Phase 5）。
3. **沙箱不是完整容器。** Landlock 只限制文件写 + (ABI≥4) TCP，不管 UDP/信号/
   `/proc`；bwrap 需要非特权 user namespace，不可用时会明确写 “unsandboxed”。
4. **审批与插件在 hub 同进程。** 审批拆进程 / 不受信插件子进程是长期项；插件
   manifest 的 `permissions` 只是声明，不参与授权。
5. **远程访问需要显式 TLS。** 默认只绑 `127.0.0.1`；非 loopback 必须
   `allow_remote`；控制台已支持 HTTPS 监听（`web.tls_*`），未配 TLS 会告警，
   不建议明文暴露。
6. **操作员助手的 `shell.exec` 不进审批。** 它以操作员权限运行白名单单条命令
   （cwd 限仓库根/状态目录，超时/进程组/输出封顶/密钥环境变量剔除），但模型能看到
   命令 stdout，也能读同 uid 可读的文件；凭据脱敏与命令放行规则按用户要求暂不收紧。
7. **pi Agent 是 Posture A（只审计、不进审批）。** 写路由 operator-only，工具执行
   写 `pi.tool.*` 审计；首屏 `GET /api/pi/state` 会**有意**拉起/握手 pi 进程；归档/
   删除/完成项目会停进程。Phase 3 的审批桥未排期。
8. **多话题对话有边界。** `create_thread` 硬上限 100（归档话题也计入；自动补建的
   兜底话题不算，反复归档可超过 100）、每话题保留 200 条消息、`chat.json` 整文件
   重写（写放大）、`active_thread_id` 全局只有一个；损坏文件会被隔离为
   `chat.json.corrupt-<ts>` 并用新默认话题启动。
9. **接入目录与 workspace_git。** 接入已有目录不隐式写骨架（缺骨架只 `warn`）；
   `security.workspace_git` 仅在 attached-rw 上显式开启时给每个任务建分支/提交；
   外部目录永不删除，回滚依赖 git 引用。
10. **权限视图是启发式展示。** `/api/permissions` 按项目/角色/规则范围估算默认结果
    与相关性（含通配规则计数），不是策略求解器；最终判定始终由 `PolicyEngine` 做出。
11. **自治与历史 roster。** 巡检的失败聚合会读取 supervisor 历史终态 `blocked/failed`
    Agent（受 `agents.roster_retention_days` 约束，默认 7 天）；健康检查 `agents.active`
    只统计仍阻塞开放任务的 blocked Agent；自治默认全关，围栏与配额见 `docs/autonomy.md`。
12. **备份不是一致性快照。** 运行中逐文件打包，不含 `run/tmp/logs/backups` 与仓库根
    `logs/operator/`；`restore` 会替换整个 state 目录（非空需 `--force` 并先自动备份）。
13. **mock 大脑不是智能。** 它按角色产出确定性的真实工作，用来验证系统；
   真智能来自外接模型。原生 tool calling/流式/配额只对真实 provider 有意义。
14. **pynng 不是 libzmq。** 与 StackFlow 的 ZMQ 不能直连；`transport/zmq_bridge.py`
   在安装 `pyzmq` 时可做桥接，未安装时明确报错。
15. **测试与前端边界**：沙箱/组播/pyzmq/真实 LLM/IPv6 等在默认测试里 skip；
    前端 i18n 覆盖主路径、依赖图固定布局、移动端未真机测试。
16. **仍待补的长期项**：审批拆进程、不受信插件子进程、projects/tasks 全量事务化、
   OpenTelemetry 导出、多 hub 强一致。

---

## 与 StackFlow / Cordis 的关系

| | StackFlow | Cordis | StackFlowOS |
|---|---|---|---|
| 层次 | L0 设备运行时 | L1 插件语义 | **L2 编排 + 完整系统** |
| 寻址 | `work_id` + 端口池 | 进程内 Context | 跨进程 work_id + 地址分配 |
| 生命周期 | setup/link/exit | effect/disposer | 单元进程 + 失败域 + 项目绑定 |
| 缺什么 | 编排、权限、租约 | 远程 Context | ——（本项目的重点） |

本项目没有 fork StackFlow，也没有重新发明 Cordis：它把两者的正确部分当作
约束（窄契约 + 可逆副作用），在它们之上补了真实世界最缺的那一层。

---

## 原始想法（立项时的原文）

> 现在的 Agent 软件，偏对话的也好，偏任务看板的也好，感觉终归是一个软件来看的。
> 我觉的是不太满足 AI 对于系统的要求。
> 在这方面走的比较远的就是 deepseek 了，dsh harness 和 super agent 是对 AI 面向人们交互的探索。
> ……
> 如果从 Cordis 开始，首先的限制就是，Cordis 是无法多设备联动执行的。
> 如果从 StackFlow 开始，也许是一个很好的选择。

完整原文与逐条展开见 [docs/vision.md](docs/vision.md)（原始判断在那份文档里保留）。
