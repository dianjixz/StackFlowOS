# StackFlowOS 架构与实现契约

> 本文是实现的唯一契约。所有模块按这里的接口、数据形状和事件名实现；
> 发现契约不合理时先改本文并通知，不要各自发明。
> 背景判断见 `docs/vision.md`：缺口在 L2 编排层，L0 用 pynng，L1 继承 Cordis 语义。

---

## 0. 一句话

**StackFlowOS 是给 Agent 住的系统**：单位（unit）像进程，项目像用户空间，
Agent 像随项目生灭的工人，权限像手机 App 的授权弹窗，事件流像 `dmesg`。

它不是一个"更好的聊天软件"，而是把 Agent 的操作放进一个**有边界、可观测、
可回滚、可授权**的运行环境。

---

## 1. 分层

```
┌────────────────────────────────────────────────────────────────────┐
│ L3 表现层   聊天对话框 + 工作面板（项目卡片/进度/任务/审批/系统设置）   │
├────────────────────────────────────────────────────────────────────┤
│ L2 编排层   sys 单元：能力目录 · 租约 · 失败域 · 事件流 · 调度         │
│             Agent 生命周期：项目随生随灭 / 管理推进 / 数据汇总         │
│             统一权限：能力 → 风险 → 策略 → 审批 → 授予 → 审计         │
├────────────────────────────────────────────────────────────────────┤
│ L1 内核     Context 树 · Service 注入 · effect/ disposer（逆序）       │
│             emit/parallel/serial/bail/waterfall 事件语义（Cordis 4）   │
├────────────────────────────────────────────────────────────────────┤
│ L0 传输     pynng：REQ/REP（控制面）+ PUB/SUB（事件面）                │
│             地址 = ipc://… 或 tcp://host:port（同一种 wire 协议）      │
└────────────────────────────────────────────────────────────────────┘
```

L0 的契约窄到只有三样东西：`work_id + action + object/data`。
换掉 pynng 不改 L2，换掉 L2 不改内核。

---

## 2. 进程与拓扑

```
                 ┌──────────────────────────────────────────┐
                 │  hub 进程（= sys 单元，work_id: sys.0）    │
                 │  ┌─────────┐  ┌──────────┐  ┌─────────┐  │
  浏览器 ──HTTP──▶│  │ Web/SSE │  │  L2 服务  │  │ 事件日志 │  │
                 │  └─────────┘  └──────────┘  └─────────┘  │
                 │        REP : RPC 服务（单元侧拨入）        │
                 │        SUB : 聚合所有单元的事件             │
                 └───────┬───────────────────────┬──────────┘
                         │ REQ/REP               │ PUB/SUB
              ┌──────────┴─────────┐   ┌─────────┴──────────┐
              │ worker 单元进程      │   │ worker 单元进程      │
              │ work_id: coder.3   │   │ work_id: lead.2     │
              │ 一个 Agent 一个进程  │   │ 一个 Agent 一个进程   │
              └────────────────────┘   └────────────────────┘
```

* **hub 进程**承载 sys 单元、Web 服务、项目/Agent 注册表、审批中心。
* **worker 进程**承载一个 Agent，自己执行本地工具（读写文件、跑命令），
  动作前通过 RPC 向 sys 申请能力。这对应真实 OS 的"进程本地执行 + 内核授权"。
* worker 由 hub 的 `AgentSupervisor` 用 `subprocess` 拉起；进程退出 = Agent 死亡。
  正常退出的 worker 由 supervisor 的 watchdog 周期回收（`reap_exited`），
  释放进程对象与日志 fd，不留下 zombie。
* **pi 子进程（可选，Posture A）**：`pi.enabled=true` 时 hub 按项目惰性拉起
  `pi --mode rpc`（cwd = 项目 workspace，会话文件在 `<state>/pi/<project_id>/`），
  工具执行只写 `pi.*` 审计事件，不经过 `approval.0`；见 §8.6。
* IPC 与 TCP 走同一条 `Envelope`，只是 URL 不同；一把开关切换：
  `transport.mode = ipc | tcp`。

### 2.1 命名

| 对象 | 形状 | 例 |
|---|---|---|
| 单元 work_id | `<kind>.<n>` | `sys.0`, `coder.3`, `lead.2`, `agg.1` |
| 项目 | `p-<n>` | `p-1` |
| 任务 | `t-<n>` | `t-7` |
| 里程碑 | `m-<n>` | `m-1` |
| Agent | `agent-<role>-<n>` | `agent-coder-4` |
| 对话话题 | `th-<10 位 hex>` | `th-3f1a9c2e77` |
| 审批请求 | `apr-<random>` | `apr-3f1a` |
| 租约 | `lease-<random>` | `lease-9c2e` |
| 事件 source（pi） | `pi.<project_id>` | `pi.p-3` |
| 事件 | 全局 `seq` + `id` | `seq=42` |

work_id 里带 `kind`，是为了让"这是什么进程"从地址上就能读出来（`ps` 的直觉）。
`unit.allocate` 与 supervisor 共用 `AgentSupervisor.fresh_work_id()`，会跳过历史
roster/counter 已占用的 id，避免 hub 重启后把新 Agent 注册到旧记录上。

### 2.2 地址

| 用途 | IPC | TCP |
|---|---|---|
| sys RPC | `ipc://<run>/sys.rpc.sock` | `tcp://<host>:<pool+0>` |
| sys 事件入口 | `ipc://<run>/sys.events.sock` | `tcp://<host>:<pool+1>` |
| 单元 RPC | `ipc://<run>/<work_id>.rpc.sock` | `tcp://<host>:<port>` |
| 单元事件出口 | `ipc://<run>/<work_id>.events.sock` | `tcp://<host>:<port>` |

* 默认 `run` = `<state>/run`（不写 `/tmp`，遵守"只在工作区写"）。
* ipc 路径长度必须 < 100 字节；超长时 `AddressAllocator` 用哈希缩短。
* tcp 端口从 `transport.port_pool_start` 起顺序分配，类似 StackFlow 的端口池。
* 单元停止后释放端口与 socket 文件；启动前清理陈旧 ipc 文件。
* 同一 state 目录只允许一个 hub：`<state>/run/hub.lock` 用 `flock` 独占，
  第二个 hub 启动即报 `UNAVAILABLE`。否则旧 hub 关闭时的 `allocator.cleanup`
  会删掉新 hub 已经绑定的 socket。

---

## 3. 线协议

`stackflowos/protocol.py` 已实现，是唯一格式来源：

```json
{
  "v": 1,
  "kind": "rpc",
  "id": "msg-3f1a",
  "src": "coder.3",
  "dst": "sys",
  "action": "approval.request",
  "object": null,
  "data": {"capability": "fs.write", "scope": {"path": "/abs/x"}},
  "ts": 1763,
  "ok": true,
  "error": null,
  "seq": 0,
  "trace": null
}
```

* `kind`: `rpc` | `reply` | `event`；其他值解码即报错。
* `reply` 复用请求的 `id`；`ok=false` 时 `error={"code","message","detail"}`。
* `event` 的 `data` 内层固定为
  `{"type","source","ts","data","project_id"?}`，`seq` 由 hub 事件日志统一编号。
* 消息上限 2MB；超出拒收。
* pynng 保留消息边界，不需要额外分帧。
* 重试语义：RPC 超时由客户端重试一次（**复用同一 `id`**）；hub 按
  `(src, id)` 做 in-flight 合并与 5 分钟结果缓存，保证 `agent.spawn` 这类
  非幂等动作只会执行一次。事件是**至少一次**，消费者按 `seq` 去重；
  控制面操作本身仍应幂等（例如 `task.claim` 返回冲突而不是重复认领）。
* REP 服务端每一路 lane 设置 5s 发送超时；对端 REQ 进程消失导致 lane 卡死时
  自动回收重建，避免 8 条 lane 被慢泄漏耗尽。

### 3.1 RPC 动作清单（sys 侧）

| action | 请求 data | 返回 |
|---|---|---|
| `sys.ping` | `{}` | `{ok, ts}` |
| `sys.info` | `{}` | 版本、uptime、transport、seq |
| `sys.hwinfo` | `{}` | `{cpu, mem, load, disk}` |
| `sys.stats` | `{}` | 单元/Agent/项目/租约/事件计数 |
| `sys.config.get` | `{}` | 当前公开配置（secret 脱敏） |
| `sys.config.set` | `{patch}` 或 section patch | 校验 + 持久化 + 热更新；仅 operator/进程内 |
| `unit.allocate` | `{kind, label?, project_id?}` | `{work_id, rpc_address, events_address, sys_events_address, transport}` |
| `unit.addresses` | `{work_id}` | 同上（worker 启动时获取 supervisor 预先分配的地址） |
| `unit.register` | 单元完整信息（见 5.1） | `{work_id, registered_at}` |
| `unit.heartbeat` | `{work_id, stats?}` | `{server_ts}` |
| `unit.release` | `{work_id, reason?}` | `{released}` |
| `unit.list` | `{kind?, project_id?, status?}` | `[...]` |
| `unit.kill` | `{work_id, reason}` | `{accepted}` |
| `lease.acquire` | `{resource, holder, ttl_s, renewable?, preemptible?, priority?, metadata?}` | `Lease` |
| `lease.renew` | `{lease_id, holder, ttl_s?}` | `Lease` |
| `lease.release` | `{lease_id, holder?}` | `Lease` |
| `lease.list` | `{holder?, resource?}` | `[Lease]` |
| `approval.request` | `{principal, capability, scope, reason, preview, project_id?, task_id?, ttl_s?}` | `ApprovalRequest` |
| `approval.status` | `{request_id}` | `ApprovalRequest` |
| `approval.use` | `{grant_id}` | `{ok}` |
| `approval.claim` | `{request_id, principal?}` | `ApprovalRequest`（按 principal 认领/校验） |
| `approval.decide` | `{request_id, decision, mode?, note?}` | `ApprovalRequest`；仅 operator |
| `approval.list` | `{status?, project_id?}` | `[ApprovalRequest]` |
| `rule.list` | `{active_only?}` | `[Rule]` |
| `rule.create` / `rule.update` / `rule.delete` | 规则字段 / `{rule_id, patch}` / `{rule_id}` | `Rule` / `{deleted}`；仅 operator |
| `project.create` | `{name, goal, created_by, auto_lead?}` | `Project` |
| `project.list` | `{status?}` | `[Project]` |
| `project.get` | `{project_id}` | `Project` |
| `project.health` | `{project_id}`（缺省取 principal 的 project） | 入住自检报告（同 `GET /api/projects/{id}/healthcheck`） |
| `project.update` | `{project_id, patch}` | `Project`（worker 只能改 `brief`） |
| `project.archive` | `{project_id}` | `{project, agents_stopped, approvals_canceled, leases_released}` |
| `project.delete` | `{project_id, confirm, purge_workspace?}` | `{deleted, name, tasks_removed, agents_stopped, workspace_purged, external_workspace_preserved}` |
| `project.attach` | `{name?, path, goal?, allow_writes?}` (HTTP/operator) | `CARD`（含 `external/workspace_mode/attached_now`） |
| `project.access` | `{project_id, allow_writes}` (HTTP/operator) | `CARD`（workspace_mode 已切换） |
| `task.create` | `{project_id, title, description?, role?, priority?, deps?, created_by?}` | `Task` |
| `task.list` | `{project_id?, status?, assignee?}` | `[Task]` |
| `task.get` | `{task_id}` | `Task` |
| `task.claim` | `{task_id, agent_id}` | `Task`（被占则 CONFLICT） |
| `task.update` | `{task_id, patch}` | `Task` |
| `task.artifact` | `{task_id, artifact}` | `Task` |
| `task.note` | `{task_id, text, author?}` | `Task` |
| `task.check` | `{task_id, item_id?, text?, done?}` | `Task` |
| `agent.register` | `{role, project_id, unit_id, task_id?, model?}` | `Agent` |
| `agent.update` | `{agent_id, patch}` | `Agent` |
| `agent.finish` | `{agent_id, summary}` | `Agent` |
| `agent.spawn` | `{role, project_id, task_id?, reason?}` | `Agent`（hub 拉起进程） |
| `agent.kill` | `{agent_id, reason?}` | `{ok}` |
| `agent.list` | `{project_id?, status?}` | `[Agent]` |
| `event.append` | 事件 `{type, data, project_id?, source?}` | `{seq}` |
| `event.since` | `{seq, limit?, project_id?, latest?, types?, source?, agent_id?, since_ts?, until_ts?}` | `[EventRecord]`（见下方说明） |
| `memory.get` / `memory.list` / `memory.set` | `{project_id, key}` / `{project_id}` / `{project_id, key, value}` | `{value}` / `{memory}` / `{ok}` |
| `capability.call` | `{name, args?, project_id?, task_id?}` | 能力目录工具结果（目标能力仍由 hub 审批） |
| `chat.send` | `{text}` | `{message_id}`（仅本地；worker 不需要） |

未知 action → `BAD_REQUEST`；handler 抛 `SfoError` → 对应 code。
`PRIVILEGED_ACTIONS`（`sys.config.set`、`rule.*`、`approval.decide/list`、
`project.create/list/delete`、`unit.kill/allocate`、`chat.send`）拒绝 worker 单元；
`unit.register/heartbeat/release`、`lease.*`、`approval.status/use/claim` 等由连接
principal 绑定身份，不接受调用方伪造。

`event.since` 的语义：带过滤参数（`types/source/agent_id/since_ts/until_ts`）时走
`EventLog.query`；否则 `seq>0` 走增量 `since`；当 `latest=true` 且 `seq<=0` 且无过滤
时返回**最近** N 条（`EventLog.query(project_id=..., limit=...)`，仍按旧→新排序）。
`event.query`（Agent 工具与系统助手工具）在没有有效 `since` 与正时间边界时会设置
`latest=true`；`since_ts=0`/`until_ts=0` 视为"未设置"（否则会被当成 1970 年上界导致
空结果）。两者都支持 `types`/`source`/`agent_id`/`since_ts`/`until_ts` 过滤，语义一致。

### 3.2 单元侧 RPC（hub → worker）

| action | data | 说明 |
|---|---|---|
| `unit.pause` | `{reason}` | 停止领取新任务，当前步骤做完 |
| `unit.resume` | `{}` | 恢复 |
| `unit.kill` | `{reason}` | 优雅退出（dispose 之后退出） |
| `unit.status` | `{}` | 当前 agent/task/step |

worker 必须实现这四个动作。

---

## 4. L1 内核（已实现，不要改语义）

`stackflowos/kernel/` 对照 Cordis 4：

| Cordis | 本实现 | 语义 |
|---|---|---|
| `ctx.provide(name, impl)` | `ctx.provide` | 服务注册，随 context 销毁 |
| `ctx.get(name)` | `ctx.get/require` | 沿父链查找；`isolate(name)` 截断 |
| `ctx.effect(fn)` | `ctx.effect` | fn 立即执行，返回 disposer；逆序执行；可重复 dispose |
| `ctx.on(name, cb)` | `ctx.on` | 监听器随 context 销毁 |
| `ctx.emit` | `ctx.emit` | 同步广播，异常隔离 |
| `ctx.parallel` | `ctx.parallel` | 全部并发，聚合异常 |
| `ctx.serial` / `ctx.bail` | `ctx.serial/bail` | 顺序执行，遇 bail 停止 |
| `ctx.waterfall` | `ctx.waterfall` | 环绕中间件，不调 `next()` 即否决 |
| `ctx.plugin(p, cfg)` | `ctx.plugin` | 子 context；服务发布到挂载点 |
| `Service` 基类 | `kernel.Service` | 构造即注册 |

附加：`ctx.on_any(cb)` 观察所有事件（事件日志/审计用），
`ctx.log` 是带层级名的 stdlib logger。

**纪律**：模块通过 `Service` 子类或 `ctx.provide` 暴露自己；
清理逻辑一律走 `ctx.effect`，不要手写 `try/finally` 藏在业务里。

---

## 5. L2 编排

### 5.1 单位（UnitRegistry）

```python
@dataclass
class UnitInfo:
    work_id: str; kind: str            # sys|lead|architect|coder|tester|reviewer|researcher|aggregator|pi|...
    label: str; project_id: str | None
    pid: int | None; host: str; transport: str
    rpc_address: str; events_address: str
    status: str                        # online|suspect|offline|quarantined
    abilities: list[dict]              # [{"name":"fs.write","scope":"project"}]
    hwinfo: dict
    started_at: int; last_seen: int
    restart_count: int = 0
    metadata: dict = {}
```

**单元不是"Agent 的容器"这么窄**：单元是系统里的执行体，有地址、租约、
生命周期、能力清单与失败域。分三层：`system`（`sys.0`、store/scheduler/gateway/
context）、`service`（审批、LLM、tool、skill、plugin、MCP 宿主）、`worker`（Agent 进程）。
`UnitRegistry` 仍记录有 pid/心跳的 worker；`App.unit_cards()` 额外登记 hub 内
in-process 服务单元，并用 `runtime.mode=in_process`、`unit://<id>` 表示它们，
不伪造 pid/rpc 地址。详细规划见 [units-plan.md](units-plan.md)。

`UnitRegistry`：`register / heartbeat / release / get / list / sweep`。
`sweep(now, offline_after)` 依据最后一次心跳把 online→suspect→offline；
每次状态迁移写事件并调用失败域。能力目录 = 在线单位的 `abilities` 并集，
回答"现在能承诺什么"，不做假：只列真实注册过的能力。

### 5.2 租约（LeaseManager）

```python
@dataclass
class Lease:
    id: str; resource: str; holder: str
    ttl_s: int; renewable: bool; preemptible: bool; priority: int
    created_at: int; expires_at: int
    status: str                        # active|released|expired|preempted
    metadata: dict
```

* `resource` 是字符串命名空间：`unit:<work_id>`、`project:<id>:lead`、
  `cap:<name>`、`file:<abs>`、`slot:<work_id>:<n>`。
* 同一 resource 同时只能有一个 active 租约；冲突 → `Conflict`，错误里带持有者。
* `preemptible` 且新请求 `priority` 更高时可抢占；被抢占者收到事件。
* `sweep(now)` 把过期租约置 `expired` 并发 `lease.expired`。
* 单位死亡时 `release_holder(work_id)` 释放其全部租约。
* **AI 敢接长任务的物理前提**：拿租约时要能回答"我占到什么时候"。
* **unit 身份租约**：每个 worker `unit.register` 时自动获取 `unit:<work_id>`
  的 renewable 租约（TTL = max(30s, 3×offline_after)），心跳续期；unit 退出、
  心跳超时或失败域回收时由 `release_holder` 释放。它让"我占着这个身份/地址到 T"
  成为可查询事实，也是 UI 状态栏"租约"计数的来源。

### 5.3 失败域（FailureManager）

```python
@dataclass
class FailurePolicy:
    kind: str                          # 单元 kind
    action: str                        # restart|fail|ignore
    max_restarts: int = 3
    window_s: float = 300.0
    quarantine_after: int = 5
```

* 每秒 tick：`registry.sweep` → 对新 offline 单位：
  释放租约 → 发 `failure.detected` → 按策略重启（budget 内）或隔离；
  超过 quarantine 阈值 → `unit.quarantined`。
* 重启由 `AgentSupervisor.restart(unit)` 回调完成；不允许无限重启。
* 项目承载者（lead）死亡：项目 `degraded=true`，发 `project.degraded`；
  lead 重新注册时清除 degraded。其他工人死亡只重置任务，不降级项目。

### 5.4 周期性汇总

`App` 内还有一个聚合循环：按 `agents.aggregator_interval_s`（默认 240s）扫描
active/review/degraded 项目，只有**任务签名变化**（任务 id/status/updated_at 或项目
状态）且当前没有在跑的 aggregator 时才拉起一个（受 max_workers 约束），避免空闲项目
每 4 分钟无限生成汇总 Agent。aggregator 只通过 `project.update` 写项目 brief，不再往
workspace 写 `brief.md`；每个项目保留最近 5 条已结束 aggregator 记录，完整历史仍在
事件流里。该循环同时按 `agents.roster_retention_days`（默认 7 天，`0` 禁用）清理
早于阈值的终态 Agent 行；`App` 启动时还会按 `storage.tmp_keep_days`（默认 7 天）
清理 `<state>/tmp` 顶层陈旧条目（跳过 symlink，best-effort）。demo 在项目进入
review 后也会立刻跑一次，确保 brief 不为空。

### 5.5 调度（Scheduler）

`select(ability, project_id=None, exclude=())`：在在线单位里按
"能力匹配 → 同项目优先 → 租约负载最低"打分返回。
只做建议，不替 Agent 做决定；调用方仍要显式 `agent.spawn` 或 `lease.acquire`。

### 5.6 事件日志（EventLog）

* append-only JSONL：`<state>/events/events.jsonl`；按
  `storage.eventlog_rotate_bytes`（默认 64MB）gzip 轮转、保留
  `eventlog_rotate_keep`（默认 5）份。
* 全局单调 `seq`；`since(seq)` 支持重放（UI 刷新/断线重连）。
* 内存保留最近 5000 条（`memory_limit`）；更早从文件/归档回读；`query()` 从新旧
  两端倒序扫描，受 `query_max_scan_records`/`query_max_scan_bytes` 预算约束。
* `subscribe()` 返回 `asyncio.Queue`；慢消费者丢弃最旧记录，不阻塞写。
* hub 每秒跑一次维护循环：`approvals.sweep()` 把过期 pending 置 `expired`（fail
  closed），`leases.sweep()` 回收过期租约。Agent 死亡/被杀/项目归档时，其名下
  pending 审批会被系统以 `deny` 关闭，避免“人走单还挂着”。
* `EventLog.EPHEMERAL_TYPES = {"chat.delta", "agent.chat.delta", "stream.chunk"}`，
  `is_transient()` 还会把所有 `*.delta`（含 `pi.delta`、`pi.thinking.delta`、
  `pi.tool.delta`）判为 transient：它们分配 `seq` 并实时广播、留在内存尾窗口，
  但不写盘、持久化回放时跳过；重启后 `seq` 从持久化最大值继续。
* `event.since`/`event.query`：过滤参数走 `EventLog.query`；`since(seq)` 保持增量
  语义；无有效游标和正时间边界时，`event.query`（Agent 工具与操作员工具同口径）以
  `latest=true` 取最近 N 条（旧→新排序）。
* `EventLog` 可被可选 SQLite backend 接管（`storage.backend=sqlite`），JSONL 与
  SQLite 不双写；`storage.consistency` 提供只读分叉检查。

### 5.7 事件目录（稳定契约）

```
sys.booted / sys.ready / sys.shutdown / sys.standby.promoted
sys.config.updated / sys.llm.updated
unit.registered / unit.online / unit.suspect / unit.offline / unit.released
unit.restarted / unit.quarantined / unit.paused / unit.state_changed
lease.acquired / lease.renewed / lease.released / lease.expired / lease.preempted
approval.requested / approval.auto / approval.decided / approval.expired
approval.timeout / approval.used / approval.claimed / approval.ui_decided / approval.notified
rule.created / rule.updated / rule.deleted
project.created / project.updated / project.progress / project.archived
project.degraded / project.completed / project.deleted / project.archive.completed
project.delete.completed / project.purge.failed / project.onboarded / project.onboard.requested
project.attach.completed / project.attached / project.access.changed / project.access.updated
project.git_rollback
task.created / task.updated / task.claimed / task.started / task.review / task.completed
task.blocked / task.artifact / task.note
agent.spawned / agent.registered / agent.queued / agent.dequeued / agent.queue_restored
agent.configured / agent.working / agent.waiting / agent.step / agent.finished
agent.blocked / agent.failed / agent.terminated / agent.timeout
operator.action
tool.invoked / tool.result / tool.denied / tool.failed
capability.called / capability.failed / capability.pending
skill.scanned / skill.enabled / skill.disabled / skill.invalid
plugin.loaded / plugin.unloaded / plugin.invalid / plugin.failed
mcp.starting / mcp.connected / mcp.disconnected / mcp.connect_failed
mcp.call_pending / mcp.tool.called / mcp.tool.failed
llm.usage / llm.context.trimmed
failure.detected / failure.action
autonomy.patrol.started / autonomy.patrol.completed / autonomy.finding
autonomy.dispatched / autonomy.approval / autonomy.policy.changed / autonomy.error
chat.message / chat.delta（typing 帧带 typing=true）/ chat.step / chat.compacted / chat.threads
agent.chat.message / agent.chat.delta / agent.chat.tool / agent.chat.state / agent.chat.thread
pi.run.start / pi.run.end / pi.settled / pi.delta / pi.thinking.delta
pi.toolcall.start / pi.toolcall.end / pi.tool.start / pi.tool.delta / pi.tool.end
pi.ui.request / pi.compaction.start / pi.compaction.end / pi.event
sandbox.capabilities / sandbox.unsandboxed / security.plugin_permissions
memory.updated / memory.corrupt / demo.seeded
```

事件 `data` 必须自包含：UI 不查库也能渲染一张卡片。
主对话的 `chat.message` / `chat.delta` / `chat.step` / `chat.compacted` 均带 `thread_id`；
`chat.threads` 携带 `{threads, active_thread_id}`，用于多标签页同步话题列表。
金额/路径/命令等敏感预览放在 `preview` 字段，UI 原样展示。
`approval.timeout` 的 `data` 含 `request_id`/`principal`/`capability`/`risk`/
`project_id`/`expired_at`/`source` 等升级线索；`pi.*` 都带 `project_id`。
以上为稳定事件的主要集合；新增/内部事件的完整清单以各模块 `eventlog.append`/
`_emit` 调用点为准（例如 `tests/test_event_trust.py` 维护远程可追加事件的 allowlist）。
失败主要通过 `failure.detected` / `failure.action` / `agent.failed` 表达；
`observability.notify_events` 默认订阅这几类中的 `failure.detected` 与 `agent.failed`
（见 §10），`unit.failed` 当前无核心发射点（历史/自治失败集合里仍可能出现该名字）。

---

### 5.8 自治中枢（autonomy）

`autonomy.0` 是一个 hub 内服务单元，也是扩展（`extensions.py` 中的
`stackflowos.autonomy`）。它把"人发现→人派工→人审批"改成受策略约束的循环：

1. **巡检**：`patrol.collect_snapshot(app)` 收集一次状态，`run_checks` 纯函数
   产出 `Finding`（只读，不写项目/任务/审批）；报告与历史写
   `state/autonomy.json`，新出现的 warn/critical 才发 `autonomy.finding`。
2. **派工**：`dispatcher.Dispatcher` 只处理带 `DispatchHint` 的 finding；
   同 fingerprint 冷却、同任务不重派、小时配额、自治在岗 Agent 上限、每轮最多
   5 个动作；建任务 `created_by=autonomy:governor` 且描述带
   `[autonomy:<fingerprint>]`；spawn 复用 `App.spawn_agent`。
3. **代理审批**：`guardian.Guardian` 对 pending 请求逐条评估，全部围栏
   （capability 白名单、硬拒绝集合、风险上限、项目/角色、workspace 路径、
   shell 正则/域名白名单、人类否决冷却、小时配额）满足才调用
   `App.decide_approval(mode="once", by="autonomy:guardian")`；`observe`
   模式只记录建议。

三个开关独立且默认关闭：`autonomy.enabled`（总闸）、`dispatch_mode`
（off/tasks/agents）、`approve_mode`（off/observe/enforce）。配置热更新通过
`on_config` 重建循环；`enabled=false` 立即停止下一轮。状态文件由 hub 锁保证
单写者，冷备接管时恢复。完整围栏与限制见 `docs/autonomy.md`。

---

## 6. 统一权限（security/）

### 6.1 能力表

| capability | risk | scope 键 | 说明 |
|---|---|---|---|
| `fs.read` | low | path | 读文件 |
| `fs.list` | low | path | 列目录 |
| `fs.write` | medium | path, bytes | 写文件（workspace 外升 high） |
| `fs.delete` | high | path | 删文件（默认不可用） |
| `shell.exec` | high | cwd, command | 执行命令（危险模式升 high） |
| `net.fetch` | medium | url | 出站 HTTP |
| `llm.chat` | low | model | 调模型 |
| `project.create` | low | — | 建项目（系统工作区） |
| `project.attach` | high | path | 接入已有本地目录（默认只读） |
| `project.access` | high | path | 切换接入目录的只读/可写模式 |
| `project.update` | medium | project_id | 改项目 |
| `project.archive` | medium | project_id | 归档项目、停止其 Agent |
| `project.delete` | high | project_id, purge_workspace | 永久删除项目记录与工作区 |
| `task.manage` | low | project_id | 建/改任务 |
| `agent.spawn` | medium | project_id, role | 拉起工人 |
| `agent.kill` | high | agent_id | 杀掉工人 |
| `unit.control` | high | work_id | 暂停/杀死单元 |
| `sys.config` | high | section | 改系统配置 |
| `approval.decide` | high | request_id | 放行/拒绝审批 |
| `data.read` | low | project_id | 读项目数据/事件 |
| `data.write` | medium | project_id | 写项目记忆 |
| `capability.call` | low | name, project_id, task_id | 调用 hub 能力目录工具（元能力，目标能力仍由 hub 审批） |

风险升级规则（`risk_of`）：
* 目标路径不在 `<state>/projects/<project>/workspace` 内 → 至少 high；
* shell 命令命中 `DANGEROUS_PATTERNS`（`rm -rf /`、`sudo`、`mkfs`、`dd if=`、
  `curl|sh`、`chmod 777 /` 等）→ high；
* URL 非 http/https → high；私网地址（loopback/RFC1918/link-local/元数据/保留/未指定，
  含 IPv4-mapped IPv6）→ high。`net.fetch` 默认拒绝私网（`security.allow_private_network`，
  默认 `false`），显式开启才允许且风险仍为 high；重定向逐跳复查（最多 5 跳）。
* `capability.call` 是 worker → hub 能力目录桥的低风险元能力：它自身的审批可被
  `security.auto_allow_low` 自动放行，但 hub 的 `capabilities.call_capability`
  在真正执行外部能力前仍必须对**目标能力**调用 `ensure_approved`（fail-closed）；
  内置工具不能经该桥绕过 worker 侧 `ToolExecutor` 的路径/审批检查。

### 6.2 策略（PolicyEngine）

```python
@dataclass
class Rule:
    id: str; effect: str               # allow|deny
    capability: str                    # 精确或 "*"
    principal: str                     # fnmatch，如 "agent.*" / "coder.3" / "human:operator"
    scope: dict                        # 模式，见下
    risk_max: str = "high"             # allow 只允许到该风险
    expires_at: int | None = None
    uses_left: int | None = None
    note: str = ""
    source: str = "rule"               # rule|grant
    created_by: str = "operator"
    created_at: int
```

`scope` 匹配模式：
* `path_prefix`：规范化绝对路径前缀（`..` 解析后再比）；
* `path_glob`：规范化后的绝对路径全匹配；`*` 不跨 `/`，`**` 跨目录，`?` 单字符（支持简单 `[...]` 字符类）；
* `command_regex`：整条命令 `re.fullmatch`；含未引用的 shell 控制符（`;`、`&&`、`||`、`|`、`&`、`(`、`)`、`<`、`>`、换行、`$(`、反引号）时，pattern 必须显式包含控制符（如 `;`、`\|`）才允许匹配；`^echo` 只匹配 `echo`，要匹配参数须写 `^echo(?:\s.*)?$`；未锚定的旧 pattern 在加载时记 warning（不静默失效）；
* `domain`：URL host 等于或以 `.domain` 结尾；
* `url_prefix`：同一 scheme/host/port 下的路径前缀（按 URL 结构比较，不按字符串前缀）；
* `project_id` / `role` / `agent_id`：精确；
* `equals`：`{key: value}` 逐项精确。

判定顺序：**deny 优先**（任意匹配 deny → deny）→ allow（risk ≤ risk_max）→
默认策略（low 按 `auto_allow_low`，medium/high 按 `medium_default/high_default`）。
每次判定都写审计（`approval.auto` 或 `approval.requested`）。

**workspace 边界按项目真实路径解析**（`PolicyEngine.workspace_for`）：托管项目是
`<projects_root>/<id>/workspace`，接入项目（`attached-ro/rw`）是操作员选择的目录。
`App` 注入 `projects.get(id).workspace` 作为 resolver；`ApprovalBroker` 的风险与
`path_prefix` 授权也用同一解析。未知/非法 id 回退到不存在的托管路径（fail closed），
不会因为接入目录在 `projects_root` 之外就拒绝所有读写——读仍是 low（默认自动放行），
写仍是 medium（人审），工作区外仍升 high。

### 6.3 审批（ApprovalBroker）

```python
@dataclass
class ApprovalRequest:
    id: str; principal: str; capability: str; scope: dict
    risk: str; reason: str; preview: str
    project_id: str | None; task_id: str | None
    status: str        # pending|approved|denied|expired|canceled
    mode: str | None   # rule|grant|auto|once|session|always
    grant_id: str | None
    created_at: int; expires_at: int; decided_at: int | None
    decided_by: str | None; note: str = ""
```

* `request()`：先查策略；allow → 直接 `approved`（`mode=rule/grant/auto`）；
  deny → `denied`；ask → 入队 `pending`，发 `approval.requested`，等待人工。
* `decide(id, decision, mode)`：`mode` ∈ `once`（一次）、`session`（1h）、
  `always`（转成永久规则）。批准即生成/复用 grant，写 `approval.decided`。
* `poll()`：过期 pending → `expired`，发事件；Agent 看到 expired 必须放弃动作。
  每次超时同时写 `approval.timeout` 事件并进入有界操作员队列
  `ApprovalBroker.timeout_queue()`（记录 `request_id`/`principal`/`capability`/
  `risk`/`project_id`/`expired_at`/`source`）；`GET /api/approvals` 返回最近 20 条
  `timeouts`，前端据此显示超时横幅并在 SSE 收到事件时弹 toast。
* `use(grant_id)`：`once` 用一次即失效；记录 `approval.used`。
* 没有人在线时，pending 到期自动拒绝（**fail closed**）。
* 所有 `request/decide/use` 都进事件日志，审计页只读事件流。
* `approval.timeout` 默认列入 `observability.notify_events`；当前没有自动改派/
  升级审批人的机制（见 `docs/known-limitations.md` 第 3 条）。

### 6.4 系统助手 = 操作员代理（特权但全审计）

系统助手（对话框里的 AI）不是普通工人，而是**操作员的代理**：人通过对话下指令，
所以它的工具调用直接执行，不进入审批队列。`session/operator.py` 维护一个封闭的
管理工具目录（项目/任务/Agent/单元/审批/规则/配置/租约/项目文件/记忆），
每一次调用追加 `operator.action` 事件，参数递归脱敏（key/token/password/… → `***`），
结果截断后入流。它可以 `approval.decide`（含 `approval.allow` / `approval.deny`
别名），也可以删除项目、改配置、写规则。

**它是 agent loop，不是一次性问答**（`session/chat.py::_agent_loop`）：
决定 → 调一个/一批 operator 工具 → 把结果回灌 → 再决定，直到给出结论。
上限全部来自 `config.operator`（设置 → 助手可热改），代码里只有兜底常量：

* 步数：`operator.max_tool_steps`（默认 12，范围 0–64；`0` = 不限制步数，此时墙钟
  预算从 240s 放宽到 1h，且仍受重复调用检测约束）；`operator.repeat_call_limit`
  （默认 1，0–10；连续发出同一工具同参数的调用达到该次数就停）；
* 回灌内容 = 渲染后的中文摘要 + 结构化 `data`，单条按
  `operator.max_tool_result_chars`（默认 65536，范围 1024–1MB；配置缺失时兜底
  `TOOL_RESULT_CHARS=6000`）截断并标注；过长会提示模型缩小范围再查；
* 每步写一条 `chat.step` 事件（工具名/参数摘要/ok），工具本身仍写
  `operator.action`——所以「助手做过什么」可以从事件流重放；
* provider 支持原生 tool_calls 时用 `operator.native_tool_schemas()`（OpenAI 风格，
  `unit.list` → `unit_list`，`string?` 记为可选参数）；不支持时退回旧的
  `{"tool":…}` JSON 协议，工具结果以「工具结果：」消息回灌；
* 步数用尽时如实说「用满了 N 步」，不假装完成。

**多话题（`ChatThread`）**：`ChatService` 维护 `_threads`（id → 话题）和持久化的
`_active_thread_id`。每个话题有独立 `messages`（≤200）、`ChatSummary`（滚动摘要）、
`usage`、标题/归档标记；`chat.json` 升级为 v2，只写 `threads` + `active_thread_id`
（**不再写顶层 `messages`/`summary` 镜像**），并用紧凑 JSON（`write_json(..., compact=True)`）。
旧单线程 v1 文件、以及带旧顶层镜像的 v2 文件都能读取并迁移成「历史对话」话题。

* 每话题同时只跑一轮回复（`_tasks: thread_id → Task`），不同话题可并行；当前回合的
  工具步骤放在 `ContextVar`（`TurnState`）里，避免并发话题串步骤/串用量；
  `_prompt_history()` / `_maybe_compact()` 默认取当前任务的话题，其次才是活动话题；
* `_agent_loop` 里的 `chat.step` 与 `_reply` 的 `chat.delta` / `chat.message` 都带
  `thread_id`；前端只把匹配当前话题的流折进可见气泡；
* 话题 CRUD：`create_thread` / `activate_thread` / `rename_thread` /
  `set_thread_archived` / `delete_thread`；归档话题只读；删除正在回复的话题返回 409；
  删除/归档当前话题自动切到最近的非归档话题，若没有（或所有话题都已归档）则新建
  一个空话题；`create_thread` 受 `MAX_THREADS=100` 硬上限约束（归档话题也计入）；
  自动兜底话题不受硬上限约束，反复归档兜底话题可使总数超过 100，需删除归档话题回落；
* 新话题首条用户消息自动生成标题（`AUTO_TITLE_CHARS=28`，含末尾省略号），重命名后
  `title_auto=false` 不再自动覆盖；新建时可指定标题；
* 历史与容错：每话题保留最近 `MAX_HISTORY=200` 条；`send_user` 把超过 8000 字的
  输入截到 8000；prompt 侧 `PER_MESSAGE_CHARS=4000` 只截历史窗口，当前用户消息以
  完整原文占据唯一槽位（>4000 字不再重复注入）；截断/坏 JSON 的 `chat.json` 会被
  隔离为 `chat.json.corrupt-<ts>` 并以新默认话题启动，坏 thread 行/重复 id 跳过；
* 前端启动先拉 `/api/state` 快照再连 SSE，快照到位前丢弃 `chat.*` 事件；刷新/切换
  话题时用 `GET /api/chat?limit=200&thread_id=...` 合并历史并保留期间 SSE 新消息；
* 停止按钮按话题取消（`POST /api/chat/cancel {thread_id}`）；取消时把部分正文 +
  「（已停止本轮回复）」写入该话题并保留工具/思考 meta；正在运行的 operator shell
  会连同进程组一起被终止；应用关停不写。

边界：
* 工人 Agent 仍然走 `approval.request`，助手身份不能替它们自动放行工作动作；
* 助手**有** `shell.exec`（`session/shell.py` + `operator.py::_shell_exec`）：
  操作员本人的权限，但不进审批队列。护栏是：`operator.shell_commands` 白名单
  单条命令（拒绝 shell 控制符与危险模式；`rm` 目标须在仓库/状态目录内）、`cwd`
  必须落在仓库根内、默认 120s / 最长 600s 超时（超时或取消杀整个进程组）、
  stdout/stderr 各按 `operator.shell_max_output_bytes`（默认 64KB）封顶、
  子进程环境剔除密钥类变量、`security.allow_shell=false` 时整体关闭、
  `security.sandbox` 非 off 时走与 worker 相同的 landlock/bwrap 包装；每次调用写
  `operator.action` 并在 `<repo>/logs/operator/<date>.log` 留尾部日志。模型能看到
  命令输出、且同 uid 可读文件不受 cwd 限制——见 `docs/known-limitations.md` 第 6 条；
* 文件读取（`project.read`/`project.files`）仍限制在项目 workspace 内；
* 删除项目在人工 UI 仍要求输入项目名；助手路径由对话指令触发，但保留完整审计；
* 这是有意的信任选择：把"人机交互入口"等同于"操作员"。若未来接不可信输入，
  应把 operator 工具降级为 approval-gated，或在会话上加签名确认。

### 6.5 执行模型

工具执行在 worker 本地，顺序固定：

```
resolve scope → risk_of → sys.approval.request → poll 直到终态
→ 校验 grant → 执行（路径/命令/cwd 再校验一次）→ approval.use → 发 tool.result
```

sys 不代替 worker 执行文件操作，因为真正干活的是设备侧的进程；
sys 负责授权与审计。这是能力委托（capability delegation），
和"内核给进程发 fd"同一类语义。**已知限制**：worker 是可信的；
若未来接外部不可信设备，需要把工具执行也搬到 sys 侧沙箱。

---

## 7. 项目与任务

```python
@dataclass
class Task:
    id: str; project_id: str; title: str; description: str
    status: str            # todo|doing|review|done|blocked
    priority: int          # 0..3
    role: str | None       # 期望的执行角色
    assignee: str | None   # agent id
    created_by: str
    deps: list[str]        # task ids
    artifacts: list[dict]  # {"type","path","title","ts"}
    checks: list[dict]     # {"id","text","done","note"}
    notes: list[dict]      # {"ts","author","text"}
    created_at/updated_at: int
    started_at/finished_at: int | None
    error: str | None

@dataclass
class Project:
    id: str; name: str; goal: str
    status: str            # planning|active|review|done|archived|degraded
    created_by: str; created_at/updated_at: int
    tags: list[str]; color: str
    milestones: list[dict]
    brief: str             # 汇总 Agent 写的进展简述
    workspace: str         # 绝对路径
    workspace_mode: str    # managed | attached-ro | attached-rw
    external: bool         # True 表示工作区是接入的已有目录
    degraded: bool
```

* 进度：`done=1.0, review=0.85, doing=0.45, todo=0, blocked=0`，按任务平均，
  输出 0–100 整数；没有任务时为 0。
* 任务状态机：`todo → doing → review → done`；`doing/review → blocked`；
  `blocked → todo`；`review → todo`（打回）。非法迁移报 `ValidationError`。
* `claim` 是原子操作：`todo` 任务一律可认领（残留的旧 assignee 视为作废并被接管，
  事件带 `previous_assignee`）；`doing` 仍不可抢占，属他人时 `CONFLICT`。
* 任务回到 `todo`（reviewer 打回、lead `task.update {"status":"todo"}`、离线/被杀/
  超时/启动回收）时自动释放认领：`assignee`、`started_at`、`finished_at`、`error`
  清空，除非同一 patch 显式给出 `assignee`/`error`。`blocked` 保留失败者记录供审计；
  重派时由 lead 先置回 `todo`（或 runner 对 `blocked` 任务先回退再认领）。
* 系统工作区：`<state>/projects/<p-id>/workspace`，由系统创建。
* 项目入住（onboarding）：**新建托管项目**时写入固定骨架 `brief.md`、`tasks/`、
  `artifacts/`、`logs/`、`tmp/`，并写入种子任务“入职自检”、记忆初值
  （goal/workspace/layout/conventions/glossary）；`sfo project health <id>` /
  `project.health` 逐项检查 `project.scope`/`agent.binding`/`workspace.*`/
  `project.goal`/`project.brief`/`board.*`/`memory.seed`/`policy.*`/`eventlog.audit`/
  `agents.active`/`agent.state` 并给出修复建议。`agents.active` 只把仍在阻塞开放任务
  的历史 `blocked` Agent 当作告警。
* 接入已有目录：`project.attach`/`POST /api/projects/attach`，目录不由系统创建；
  默认 `attached-ro`（Agent 只能读/列，`fs.write/fs.delete/shell.exec` 在 worker
  侧直接拒绝），显式 `allow_writes=true` 才是 `attached-rw`。同一路径重复接入会
  返回已有项目。**接入时不会隐式写骨架**（即使 attached-rw 也以
  `write_files=False` 走 onboard）；缺骨架在健康检查里标 `warn`，提示"接入已有目录
  不强制骨架，勿污染仓库"，不再建议对已有目录运行 `sfo project scaffold`；只有
  操作员显式执行 `sfo project scaffold` / `POST .../onboard` 才写（attached-ro 拒绝）。
  归档/删除只删项目记录，**绝不删除外部目录**。
* workspace git（可选）：`security.workspace_git=true` 时，仅对带 `task_id` 的
  attached-rw 任务启用每任务分支 `task/<project>-<task>` 并在任务结束尝试提交
  （`workspace_git_commit`）；工作区必须是 git 仓库根，或由 `ensure_repo()` 初始化
  （嵌套在更大仓库里的子目录会被拒绝）。`GET /api/projects/{id}/git` 只读查看，
  `POST /api/projects/{id}/git/rollback` 仅 operator 且只允许 attached-rw；脏工作区
  默认 409，`force=true` 先存 `refs/sfo-rollback-stash/*`。不 push、不配 remote、
  禁用 git hooks。
* 归档：先停止该项目全部 Agent 与 pi 进程（`notify_project_closed`）、取消其 pending
  审批、释放项目租约，再把状态置 `archived`；工作区保留。
* 删除：`project.delete` 需要 `confirm` 等于项目名（或 id）；先停 Agent 与 pi 进程、
  取消审批、释放租约，再从 store 删除项目及其任务；仅对系统工作区执行
  `rmtree(<projects_dir>/<id>)`（路径校验）。外部目录永远保留，结果里
  `external_workspace_preserved=true`。事件流保留 `project.deleted` 记录。
* 完成：`complete_project` 把 review 任务置 done、项目置 done，并停止该项目 Agent 与
  pi 进程、写 `project.completed`。
* 持久化：`<state>/state/projects.json`（全量、原子替换）；
  ID 计数器在 `<state>/state/counters.json`。
* 每次变更发事件；卡片投影 `project.card()` 由 app 拼上 agents 统计后返回。
  `card.milestones` 是**数量**（不是数组），`card.total_tasks` 由 app 补上；
  UI 对两种形状都兼容。

---

## 8. Agent 模型

### 8.1 角色

| role | 生命周期 | 工具域 | 职责 |
|---|---|---|---|
| `lead` | 与项目同生灭 | 全项目（除高风险） | 拆解目标、建任务、派工、推进、汇总 |
| `coder` | 随任务生灭 | fs.*, shell（项目内） | 写代码/文档，跑自检 |
| `architect` | 随任务生灭 | fs.write, data.read | 设计，写设计文档 |
| `researcher` | 随任务生灭 | net.fetch, fs.write | 调研，写调研结论 |
| `tester` | 随任务生灭 | shell.exec, fs.read | 跑测试，写测试报告 |
| `reviewer` | 随任务生灭 | fs.read, data.read | 审产物，通过/打回 |
| `aggregator` | 周期性，项目内 | data.read, project.update | 数据汇总，更新 brief |
| `assistant` | hub 内常驻 | operator 工具目录 + 受限 `shell.exec` | 对话框里的系统助手（不在 worker 进程内） |

* "随项目生灭"由 `AgentSupervisor.archive(project)` 保证：归档即杀光 subprocess。
* lead 随项目创建自动拉起（`agents.auto_spawn_project_lead`）。
* 每个 Agent 一个进程（= 一个 unit），`unit.kind` 等于 role。
* Agent 状态：`spawning → idle → working → waiting → done|blocked|failed|dead`。
  `blocked` = 缺前置条件/预算到限（无 project scope、workspace 缺失、任务不存在/
  已被认领、max_steps、任务超时、工具次数上限、连续失败）；`failed` = 执行期真的
  出错（异常、LLM/工具崩溃）。两者都带非空 `error` 与机器可读 `error_code`；
  UI/事件流分开显示，避免把“补一个前置条件”误判成“查 bug”。

### 8.2 Agent 运行循环（worker 进程）

```
connect(sys.rpc) → unit.addresses → bind own rpc/events → unit.register
→ agent.register → 领取任务（lead/worker 不同）
→ loop: brain.step() → tools.run()（带审批） → task.update → agent.update
→ agent.finish → unit.release → dispose → exit
```

`unit.allocate` 由 supervisor（或 `attach`/手动接入）在拉起进程前调用；worker 启动后
用 `unit.addresses` 取回 hub 预先分配的地址，再 `unit.register`；`work_id` 由
`AgentSupervisor.fresh_work_id()` 生成，避免复用历史 roster id。
* 心跳：每 `agents.heartbeat_s` 一次 `unit.heartbeat`。
* 循环上限 `agents.max_steps`（默认 32）。lead 在容量满/工人尚在启动时不会直接
  结束，而是冷却 → 重新 `task.list` → 重试派工，直到没有 todo/doing 才交回人工评审。
* pause/kill 通过单元侧 RPC 实现；kill 走优雅 dispose。
* 崩溃由 hub 发现（心跳超时）并按失败域处理。

### 8.3 工具

`agents/tools.py` 注册工具：名称、capability、参数 schema、执行函数。
工具一律经过 `ToolExecutor`：

* 路径限制在项目 workspace（`resolve()` 后校验）；`..` 逃逸直接拒绝；
  只读（attached-ro）项目里 `fs.write`/`fs.delete`/`shell.exec` 在执行器就拒绝；
* shell 用 `wrap_shell_command`（按 `security.sandbox` 包装），cwd 限制、超时、
  环境变量剔除密钥类变量（不传 `SFO_LLM_API_KEY` 等）；
* 输出截断到 20KB，完整输出写 `artifacts/<tool>-<ts>.log`；
* 每次调用发 `tool.invoked` / `tool.result`。

工具清单：`fs.read/list/write/delete`、`shell.exec`、`net.fetch`、
`capability.call`、`task.create/list/update/artifact/note`、
`project.get/health/update/archive/delete`、`agent.spawn/kill/list`、
`event.query`、`memory.get/list/set`、`unit.list`、`wait`。

### 8.4 大脑（ai/）

```python
class Brain(Protocol):
    async def next_action(self, view: AgentView) -> Action  # tool call or finish
    async def chat(self, messages: list[dict]) -> str
```

* `MockBrain`：确定性、离线、可测试。按 role 生成真实产物
  （写文件、跑命令、写评审），**不是假的 UI 动画**。
* `LLMBrain`：OpenAI 兼容 `/chat/completions`，工具调用用 JSON 协议：
  `{"tool":"fs.write","args":{...}}` / `{"finish":{"summary":"..."}}`。
  用 stdlib `urllib`，不引入第三方依赖。
  工具名内部一律带点号（`fs.read`、`shell.exec`）；provider 侧必须是 wire-safe
  的 `fs_read` / `shell_exec`（OpenAI/Anthropic/Gemini 拒绝点号），由
  `provider_tool_name` / `internal_tool_name` 双向转换。原生 `tool_calls` 与
  文本 JSON 回退两条解析路径都回译成内部名，执行入口 `get_tool` 也接受
  两种写法；真正未知的工具仍报错并列出可用工具。
* 助手对话：provider=mock 时用规则意图（查状态/建项目/派工/审批提示）；
  其他 provider 走原生 tool_calls 的多步循环（步数/重复/结果上限见 §6.4 与
  `config.operator`），工具走 operator 目录：不进审批队列，但每次调用都写
  `operator.action`。

### 8.5 Agent 对话（per-agent conversation）

「Agent」花名册里的每个成员都是对话入口：点击后进入 `#agent/<id>`，由
`AgentChatService`（`session/agent_chat.py`）托管该 Agent 的独立线程。

* **线程**：一个 Agent 一个线程，持久化在
  `<state>/state/agent-chat/<agent_id>.json`（最多 400 条，消息角色
  `user|assistant|system`；assistant 的 `meta.tools` 保存工具卡片）。
* **一轮**：用户消息先落盘并广播 → 组装 system prompt（OS 协议 + 角色职责 +
  角色工具目录 + 项目/任务/工作区/近期事件）→ LLM 工具循环（最多 8 步）→
  分块流式输出 → assistant 消息落盘。同一 Agent 同时只允许一轮（409）；
  刷新页面或从另一标签页打开时，`GET .../chat` 会带上正在执行轮的 `draft`
  （工具卡片正在等待审批也能看到）。
* **工具与权限**：工具集来自该角色；`ToolExecutor` 在项目 workspace 内执行。
  `_AgentSys` 用 `agent_id`/project/task 构造一个合成 unit principal，所有
  `task.*`/`project.*`/`agent.*` 调用仍走
  `App.handle_rpc_action(external=True)` 的作用域检查，审批请求的 owner 是该
  Agent，事件由 hub 以 `agent:<id>` 盖章。因此**角色工具、workspace 限制、
  审批队列和审计与 worker 进程一致**；附着的只读项目或已归档项目不能写文件/跑命令。
* **停止/清空**：取消当前 turn 时会拒绝该轮创建的待审批请求，避免审批中心出现
  “执行者已经不在”的悬挂项；清空线程会先停止本轮再删除线程文件。
* **事件**：`agent.chat.message`（完整消息）、`agent.chat.delta`（流式/typing，
  ephemeral）、`agent.chat.tool`（工具卡状态 running/ok/failed/denied）、
  `agent.chat.state`（busy）、`agent.chat.thread`（清空）。
* **边界（有意的取舍）**：对话轮运行在 hub 内，不复活也不中断该 Agent 的
  worker 进程；它让已结束的 Agent 仍可被人类点名继续工作，代价是这一轮的工具
  执行不在独立进程里。高风险动作仍必须经审批，作用域检查不变。若 Agent 的
  worker 正在执行任务，对话轮不会替它领取 task；两者对同一 workspace/任务的写操作
  由审批/规则和人工协调。

### 8.6 pi Agent（可选，Posture A）

`pi_agent/` 扩展把本机 pi CLI 的 `--mode rpc` 子进程接到控制台「pi Agent」屏；
它默认关闭（`pi.enabled=false`），与工人 Agent / 能力目录相互独立。

* **进程模型**：`PiRuntime` 按项目惰性拉起一个 `pi --mode rpc`（cwd = 项目
  workspace，`--session-dir <state>/pi/<project_id>`）；`max_processes`（默认 4）
  满时按 LRU 淘汰，`session_ttl_s`（默认 1800s）回收空闲进程（busy 中不回收）。
  stdin/stdout 走严格 JSONL（只按 LF 分帧），stderr 只做诊断；握手用 `get_state`。
* **会话续接**：`active-session.json` 记录当前会话；进程回收/重启后优先续接该
  会话，没有标记时回退到最新非空 `.jsonl`；坏会话文件告警后以新会话兜底。
* **姿态 A**：pi 自己的工具在 workspace 里直接执行，**不经过 `approval.0`**；
  SFO 通过 `bridge.translate` 把 `tool_execution_start/end` 投影成持久的
  `pi.tool.start` / `pi.tool.end` 审计事件（`_clip` 到 4000 字符），流式
  `pi.delta` / `pi.thinking.delta` / `pi.tool.delta` 为 ephemeral。写路由只允许
  operator，读路由登录可读。
* **首屏行为**：`GET /api/pi/state` 经 `_forward→PiRuntime.command→acquire`，
  进程不存在时会**有意**拉起并握手，因此打开 pi 屏就能看到 PID。
* **生命周期**：`PiExtension.on_project_closed` 由 `App.archive_project`/
  `delete_project`/`complete_project` 经 `extensions.notify_project_closed` 调用，
  停止该项目的 pi 进程（删除时在清 workspace 前）；`POST /api/pi/stop` 可手动停止；
  `stop_all()` 在 hub 正常关闭时执行。硬杀 hub（SIGKILL）仍可能留下孤儿 pi 进程。
* **模块**：`pi_agent/runtime.py::PiRuntime`、`pi_agent/bridge.py::translate`、
  `pi_agent/api.py::PiExtension`、`config.py::PiCfg`；路由与界面见 `docs/team/pi.md`。

---

## 9. Web 与 UI

### 9.1 HTTP API（同源；默认 loopback，远程绑定需显式 allow_remote）

`web.host` 默认 `127.0.0.1`；配置层拒绝 `0.0.0.0`、`::`、`*`、空值以及任何非
loopback 地址，除非显式设置 `web.allow_remote = true`（CLI 对应
`--allow-remote`）。`transport.host` 同理，但由独立的 `transport.allow_remote`
控制，二者互不放行。**TLS 监听已实现**：`web.tls_cert` 与 `web.tls_key` 同时
给出时控制台直接用 HTTPS 监听（`web.tls_min_version` 默认 TLSv1.2，cookie 自动加
`Secure`）；非 loopback 且未配 TLS 会在启动日志与 `server.security_notes` 告警，
远程部署仍建议置于 SSH 隧道/带鉴权反代/TLS 之后。Host/Origin 白名单是请求层准入，
不能替代监听地址策略。

统一响应：`{"ok": true, "data": ...}` / `{"ok": false, "error": {...}}`。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/healthz` | 匿名存活探针（systemd/监控用；只返回 status/transport，不含项目数据） |
| GET | `/api/health` | 存活（需认证；版本/uptime/units + eventlog/leases/extensions 健康；不健康时 503） |
| GET | `/api/state` | 快照：sys/units/projects/agents/leases/approvals/rules/events(尾 80)/chat(80)/chat_threads/chat_active_thread_id/context/stats/config |
| GET | `/api/events` | 事件查询：`since`/`limit`/`project_id`/`types`/`source`/`agent_id`/`since_ts`/`until_ts` |
| GET | `/api/console` | 审计/事件控制台（过滤 + 有界历史扫描） |
| GET | `/api/events/stream` | SSE：`since`（>0 增量，0=内存尾窗口）、`limit`、`heartbeat`（1–300s），发送前校验并受 `web.sse_max_clients` 限制 |
| POST | `/api/chat` | `{text, thread_id?}` → `{message_id, message, thread, active_thread_id}`，回复走 SSE |
| GET | `/api/chat?thread_id=&limit=` | 指定/当前话题的历史消息（`limit` 默认 100、最大 200）+ `busy` / `thread` |
| POST | `/api/chat/cancel` | `{thread_id?}` 停止当前/指定话题的回复 |
| GET/POST | `/api/chat/threads` | 话题列表（含归档/忙碌/当前标记）/ 新建 `{title?}`（自动设为当前） |
| POST | `/api/chat/threads/{id}/activate` | 切换当前话题 |
| PATCH | `/api/chat/threads/{id}` | `{title?}` 重命名；`{archived?}` 归档/恢复 |
| DELETE | `/api/chat/threads/{id}` | 删除话题（忙时 409；当前话题自动切换） |
| GET/POST | `/api/projects` | 列表 / 创建 `{name, goal}` |
| POST | `/api/projects/attach`、`/api/projects/open` | 接入已有目录 `{path, name?, goal?, allow_writes?}`；默认只读、不写骨架 |
| GET/PATCH | `/api/projects/{id}` | 详情 / 更新（status, brief） |
| POST | `/api/projects/{id}/archive` | 归档（杀 Agent、停 pi、取消审批、释放租约） |
| POST | `/api/projects/{id}/access` | `{allow_writes}` 切换 attached-ro/rw |
| DELETE/POST | `/api/projects/{id}`、`/api/projects/{id}/delete` | 删除项目（需 `confirm`=项目名/id；外部目录永不删） |
| POST | `/api/projects/{id}/complete`、`/api/system/complete/{id}` | 人工确认项目完成（停 Agent/pi） |
| GET | `/api/projects/{id}/healthcheck` | 入住自检报告（`ready`/`checks`/`fix`/`agents.active` 等） |
| POST | `/api/projects/{id}/onboard` | 幂等重放骨架 + 种子任务 + 记忆（显式写文件） |
| GET/POST | `/api/projects/{id}/tasks` | 任务列表 / 创建 |
| PATCH | `/api/tasks/{id}` | 更新状态/说明/优先级 |
| POST | `/api/tasks/{id}/note`、`/api/tasks/{id}/check` | 追加备注 / 勾选验收项 |
| GET | `/api/approvals` | 待审批列表 + 最近超时队列 `timeouts`（20 条） |
| GET | `/api/approvals/{id}` | 单个审批详情（含受限的完整 preview） |
| POST | `/api/approvals/{id}/decide` | `{decision: allow|deny, mode: once|session|always, note}` |
| GET/POST | `/api/rules` | 规则列表 / 新建 |
| DELETE | `/api/rules/{id}` | 删规则 |
| GET | `/api/permissions` | 只读权限视图：`project_id`/`agent_id`（角色、默认结果、规则相关性、待审批；viewer 可读） |
| GET | `/api/units`、`/api/units/summary`、`/api/units/{id}` | 单元列表 / 汇总 / 描述符 + 依赖图 + 最近状态事件 |
| POST | `/api/units/{id}/probe`、`/api/units/{id}/actions`、`/api/units/{id}/kill` | 探针 / 描述符声明的动作（probe/restart/disable/enable/drain/undrain）/ 终止 |
| GET | `/api/agents` | Agent 列表 |
| POST | `/api/agents` | `{role, project_id, task_id?}` 手动派工 |
| GET | `/api/agents/queue`、POST `/api/agents/queue/{id}/cancel` | 派工队列 / 取消排队项 |
| DELETE | `/api/agents/{id}` | 杀 Agent |
| GET | `/api/agents/{id}/chat` | 该 Agent 的线程 + 实时 `draft`（工具卡/typing） |
| POST | `/api/agents/{id}/chat` | `{text}` → 202，回复走 `agent.chat.*` SSE |
| POST | `/api/agents/{id}/chat/cancel` | 停止当前轮并拒绝该轮的待审批 |
| DELETE | `/api/agents/{id}/chat` | 清空该 Agent 的线程 |
| GET | `/api/llm/test`、`/api/llm/usage`、`/api/llm/models` | 测试连接 / token 用量与成本 / 可用模型（`/api/llm/test` 也接受 POST） |
| GET/PATCH | `/api/config` | 系统设置（secret 脱敏；PATCH 回 `***` 还原当前值） |
| GET | `/api/leases` | 活跃租约 |
| GET | `/api/projects/{id}/git` | attached-rw 的 git 分支/HEAD/提交/diff 摘要（只读） |
| POST | `/api/projects/{id}/git/rollback` | 回滚到 ref（operator；脏工作区需 `force`，否则 409） |
| GET | `/api/capabilities` | 能力目录（`type=tool|skill|plugin|mcp_tool`，`project_id`） |
| GET | `/api/skills` | Skill 列表 |
| POST | `/api/skills/{id}/enable`、`/api/skills/{id}/disable` | 全局或项目级启用/停用（operator） |
| GET | `/api/plugins` | 受信 in-process 插件列表 |
| POST | `/api/plugins/{id}/load`、`/api/plugins/{id}/unload` | 热加载 / 卸载（operator） |
| GET | `/api/mcp/servers` | MCP server 列表 |
| POST | `/api/mcp/servers/{name}/connect`、`/api/mcp/servers/{name}/disconnect` | 连接 / 断开（operator） |
| GET | `/api/mcp/tools` | MCP 工具列表 |
| POST | `/api/mcp/call` | 调用 MCP 工具（走审批/审计） |
| GET | `/api/autonomy`、`/api/autonomy/status` | 自治：策略/计数/findings/报告/历史/派工与审批记录 |
| POST | `/api/autonomy/patrol` | `{dry_run?}` 立即巡一轮（operator） |
| PATCH | `/api/autonomy/policy` | 局部自治策略，校验+持久化+热生效（operator） |
| POST | `/api/pi/command`、`/api/pi/stop`、`/api/pi/ui/respond` | pi：转发 RPC 命令 / 停止项目进程 / 回应 UI 请求（operator；`command` 拒绝 `extension_ui_response`） |
| GET | `/api/pi/state`、`/api/pi/thread`、`/api/pi/models`、`/api/pi/status` | pi：`get_state`（首屏会拉起进程）/ 权威消息 / 模型 / runtime 表（已登录） |
| GET/POST/DELETE | `/api/sessions`、`/api/sessions/rotate`、`/api/sessions/{id}`、`/api/logout` | 服务端会话列表 / 轮换 cookie / 撤销 / 登出 |
| GET | `/api/metrics` | Prometheus 文本格式（需认证） |
| POST | `/api/notifications/test` | 发送一条测试 webhook 通知（operator） |
| GET | `/api/discovery/peers` | mDNS 发现的节点（`cluster.discovery=mdns` 时） |

SSE 帧：`data: <EventRecord JSON>\n\n`，建连先发 `retry: 2000`；每 `web.sse_heartbeat_s`
（默认 15s）一行 `: ping\n\n`。`since=0` 回放内存尾窗口（可能含 ephemeral），
`since>0` 按 `EventLog.since` 增量；前端断开后用 `since=lastSeq` 重连补齐，并在
首次启动时先取 `/api/state` 快照、快照到位前忽略 `chat.*` 事件。
扩展路由来自 `extensions.py` 的 `routes()`；viewer 角色在 server 层对非 GET/HEAD
请求统一 403（`/api/logout` 除外）。

### 9.2 UI 结构（手机 OS 隐喻）

* **路由与导航**：`webui/src/shell/manifest.ts` 注册九个屏，分三组：
  工作区「对话 / 项目 / Agent / pi Agent」、平台「单元 / 审批 / 事件 / 自治」、
  系统「设置」。深链 `#agent/<id>`、`#/projects/<id>`、`#/pi/<project>` 可用。
* **状态栏**：系统名、host、在线单元数、租约数、待审批徽标、时间/主题/语言。
* **主界面（对话）**：首屏是对话框 + 右侧「现场」面板（项目卡片、在岗 Agent、
  当前话题上下文用量、实时事件）；现场面板过滤 `*.delta`/typing、巡检心跳
  （`autonomy.patrol.*`）与 `lease.renewed` 等噪声。
* **项目**：列表（状态/进度/任务计数、创建、接入已有目录）与详情（任务看板、
  依赖图、Git 面板、健康检查、Agent 权限区块、归档 / 永久删除二次确认）。
* **Agent**：花名册（按项目分组、角色/状态过滤、派工）与单 Agent 对话
  （角色工具、现场、权限卡、停止/清空）。
* **pi Agent**：`#/pi` 选项目，`#/pi/<project>` 显示 pi 会话、工具卡、现场与
  模型/压缩/刷新/结束进程操作；viewer 隐藏输入框且后端写路由 403。
* **单元**：分层进程表（system/service/worker）、描述符抽屉、requires/wants 依赖图
  （固定布局）、最近事件、probe/restart/disable/enable/drain/undrain。
* **审批**：待审批卡片（风险色、capability、scope、preview、理由、TTL 倒计时），
  一键 `允许一次 / 允许 1 小时 / 总是允许 / 拒绝`；**放行规则编辑器在本屏**；
  最近审批超时横幅（来自 `GET /api/approvals.timeouts` 与 `approval.timeout` SSE，
  同时弹 toast）；已决定审计时间线。
* **事件**：实时事件流（类型 / 项目 / 搜索 / 暂停跟随 / 行内展开原始 JSON）；
  默认隐藏 `autonomy.patrol.*` 巡检心跳，可显式打开开关。
* **自治**：巡检发现、自主派工、代理审批理由；开关/模式/配额/能力白名单；
  一键巡检与急停。
* **设置**：五个 tab —— 常规（系统信息、语言、主题）、安全（默认策略、审批 TTL、
  会话撤销/轮换/登出）、AI（用量、预算、路由、JSON 编辑）、助手（`operator` 步数、
  重复调用、Shell 白名单/超时/沙箱、`allow_shell`）、能力（Skills、Plugins、MCP）。
* **视觉**：React 19 + Astryx；深色/浅色/跟随系统、中英双语、窄屏单列；动效只用于
  状态变化，不做装饰性动画；`webui/src/ui/Placeholder.tsx` 等未使用占位已清理。

---

## 10. 配置（`stackflowos/config.py` 已实现）

优先级：内置默认 < `<state>/config.json` < 环境变量。
环境变量：`SFO_ROOT`、`SFO_STATE_DIR`、`SFO_WEB_PORT`、`SFO_TRANSPORT_MODE`、
`SFO_LLM_PROVIDER`、`SFO_LLM_BASE_URL`、`SFO_LLM_MODEL`、`SFO_LLM_API_KEY`、
`SFO_STORAGE_BACKEND`、`SFO_STORAGE_SQLITE_PATH`、`SFO_EVENTLOG_ROTATE_BYTES`、
`SFO_EVENTLOG_ROTATE_KEEP`、`SFO_LEASE_FENCING`、`SFO_LEASE_FENCING_PATH`、
`SFO_LEASE_CLOCK_SKEW_S`、`SFO_NODE_ID`。

默认：ipc、web 17800、mock LLM、心跳 2s、离线 8s、审批 TTL 300s、
沙箱 off、TLS 未配证书时关闭（配证书即 HTTPS）、mDNS off、storage json、
lease fencing on、autonomy 全关、pi 关闭、operator 步数 12。
所有运行期文件都在 `<repo>/.stackflowos/` 下。
（例外：系统助手 `shell.exec` 的日志写到仓库根 `logs/operator/`，已 gitignore；
它不在 state 目录内，也不进 `sfo backup`。）

新增 section（校验在 `config.py::_validate_section`）：

* `system`：`name/host_label/language`
* `web`：`host/port/allow_remote/trusted_hosts/sse_heartbeat_s/sse_max_clients/
  cookie_ttl_days/tls_cert/tls_key/tls_min_version/launch_token_single_use/
  session_max/users[]`
* `security`：`auto_allow_low/medium_default/high_default/approval_ttl_s/grant_ttl_s/
  shell_timeout_s/shell_max_timeout_s/shell_log_max_bytes/allow_shell/
  allow_private_network/max_preview_chars/preview_store_chars/memory_max_bytes/
  memory_max_total_bytes/memory_max_projects/sandbox/sandbox_allow_network/
  sandbox_tmp_mb/workspace_git/workspace_git_commit/audit_redact/
  audit_max_field_chars/net_pin_dns`
* `operator`：`max_tool_steps`（0–64，默认 12，0=不限）、`repeat_call_limit`
  （0–10，默认 1）、`shell_commands[]`（非空白名单）、`shell_timeout_s`、
  `shell_max_output_bytes`（1024–16MB）、`max_tool_result_chars`（1024–1MB）
* `llm`：`stream/rpm/tpm/max_concurrency/max_context_tokens/project_token_budget/
  price_per_1k_input/price_per_1k_output/circuit_threshold/circuit_cooldown_s/
  fallback[]/routes[]/retries/retry_backoff_s`
* `agents`：`heartbeat_s/offline_after_s/max_workers/max_steps/task_poll_s/
  auto_spawn_project_lead/aggregator_interval_s/restart_limit/restart_window_s/
  task_timeout_s/max_tool_calls_per_task/queue_max/config_reload_s/
  context_backend/context_path/context_max_tokens/context_compact_at/
  context_keep_tail/roster_retention_days`
* `pi`：`enabled/command[]/node/args[]/provider/model/session_ttl_s/max_processes/
  startup_timeout_s/command_timeout_s/env{}`（默认关闭；`env` 按密钥脱敏）
* `autonomy`：`enabled/interval_s/on_start/report_keep/task_idle_s/
  approval_age_s/failure_window_s/failure_threshold/dispatch_mode/
  dispatch_max_agents/dispatch_max_tasks_per_hour/dispatch_max_spawns_per_hour/
  dispatch_cooldown_s/approve_mode/approve_risk_max/approve_capabilities[]/
  approve_projects[]/approve_roles[]/approve_max_per_hour/approve_min_age_s/
  approve_deny_cooldown_s/approve_max_agents_per_project/approve_shell/
  approve_shell_patterns[]/approve_domains[]`（默认全关；硬件拒绝删除/系统/项目
  管理类能力进入自动审批白名单）
* `skills`：`dirs/enabled/inject_max_chars/inject_max_tokens/max_skills`
* `plugins`：`dirs/enabled/max_plugins/allow_untrusted`（当前仅 trusted in-process）
* `mcp`：`servers[]/call_timeout_s/max_servers/max_tools`
* `observability`：`metrics_enabled/webhooks[]/notify_events[]/notify_timeout_s/
  log_rotate_bytes/log_rotate_keep/backup_keep`；`notify_events` 默认
  `approval.requested/approval.expired/approval.timeout/failure.detected/
  agent.failed/sys.booted/sys.shutdown`
* `storage`：`backend/sqlite_path/eventlog_rotate_bytes/eventlog_rotate_keep/
  tmp_keep_days`
* `cluster`：`discovery/service_type/advertise/standby/standby_poll_s/
  lease_fencing/lease_clock_skew_s`
* `/api/config` 对 `api_key/token/secret/password/authorization` 等返回 `***`；
  PATCH 回传 `***` 时由 `Config.apply` 还原为当前值，不会把掩码写盘。

---

## 11. 目录与所有权

```
stackflowos/
  protocol.py errors.py config.py cli.py app.py worker.py
  permission_view.py         只读权限视图（/api/permissions）
  capabilities.py            能力目录（tool/skill/plugin/mcp_tool 聚合）
  memory.py                  项目记忆（JSON 或 SQLite backend）
  extensions.py              可选子系统加载器 + on_config/on_project_closed 契约
  util/                      jsonio/logging/redact/net 等
  kernel/                    context/events/service（Cordis 风格 L1）
  transport/                 address.py nng.py（L0）/ discovery.py（mDNS）/ zmq_bridge.py（可选 pyzmq）
  l2/                        registry.py leases.py failure.py scheduler.py eventlog.py
  security/                  capabilities.py policy.py approvals.py rpc_auth.py sandbox.py
                             sessions.py control.py plugin_audit.py
  projects/                  models.py store.py onboarding.py health.py
  agents/                    models.py roles.py tools.py brain.py runner.py supervisor.py
                             context.py sandbox.py queue.py hotreload.py extension.py
                             api.py git_api.py workspace_git.py templates.py
  ai/                        llm.py providers.py prompts.py telemetry.py limits.py context.py llm_api.py
  autonomy/                  service.py api.py patrol.py dispatcher.py guardian.py models.py
  session/                   chat.py chat_context.py agent_chat.py operator.py shell.py
  pi_agent/                  runtime.py bridge.py api.py（pi --mode rpc，Posture A）
  units/                     worker.py（每 Agent 一进程）/ control.py（探针/动作/依赖/UnitClient）
  web/                       server.py api.py auth.py
  webassets/                 index.html assets/（构建产物，hub 直接托管）
  skills/                    SkillRegistry + manifest 校验 + prompt 注入 / routes
  plugins/                   PluginLoader（受信 in-process Cordis apply）/ routes
  mcp/                       MCP stdio host / client / routes
  observability/             metrics.py notifications.py backup.py logging.py
  storage/                   JSON/SQLite backend + migrate.py + consistency.py
  deploy/                    Dockerfile、stackflowos.service（安装为 stackflowos-hub.service）、
                             stackflowos-backup.service/.timer、README
webui/                       React 19 + Astryx 源码（Vite；构建到 webassets）；
                             tests/ 为 node:test 行为测试
tests/                       后端 unittest 风格用例（pytest 运行）
```

---

## 12. 测试

* 用例以 stdlib `unittest` 风格编写，由 **pytest** 运行；当前全量约 **1700 用例**，
  精确 passed/skipped 见 `docs/worklog.md` 2026-12-17 当日记录。
  仓库自带 `.venv`（已装 pytest 9.2 + pynng + pytest-subtests）；统一入口
  `scripts/test-report.sh` 按 `$SFO_PYTHON` → `.venv/bin/python` →
  `/tmp/sfo-venv/bin/python` → `python3` 选解释器，并汇总 skip 原因。
* 每个模块自带单测；异步用 `unittest.IsolatedAsyncioTestCase`；`tests/conftest.py`
  提供临时目录/IPC 路径 helper 与测试隔离。
* 集成测试：真实起 hub + worker 子进程（ipc 与 tcp 各一遍），
  验证：注册/心跳/租约/审批/任务完成/事件落盘/Web API/SSE；
  以及 SIGKILL 一个工人后：offline 检测 → 租约释放 → 失败域重启替代。
* 前端：`cd webui && npm test`（node:test：`pi-event-window.test.mjs` 与 store
  行为测试）；`npm run typecheck` / `npm run build` / `scripts/build_webui.sh` 做类型与
  构建门禁；其余前端契约由 `tests/test_front_*.py` 覆盖。
* IPC 测试的临时目录放在浅层系统临时目录（`$TMPDIR/sfo-tests`，可用 `SFO_TEST_TMPDIR`
  覆盖），不放在仓库内：unix socket 路径受 `sockaddr_un` 上限约束（代码自设
  `MAX_IPC_PATH_BYTES = 100`）。若检出路径仍使套接字路径超限，测试以明确原因 skip，
  而不是失败。
* 需要宿主能力的用例（Landlock、`SFO_TEST_MDNS=1`、pyzmq、openssl、IPv6、git、
  POSIX 进程组、pytest-subtests）在条件不满足时明确 skip；清单见
  `docs/known-limitations.md` 第 15 条。

## 13. 非目标 / 长期项（更新于 2026-12-17）

* **多 hub 强一致**：只做同状态目录冷备（`cluster.standby`），没有选主/quorum/分片。
* **完整容器沙箱/独立 worker 用户**：Landlock/bwrap 已接入，但同 OS 用户仍是边界；
  多租户需要独立 uid/容器。
* **不受信插件子进程**：当前插件是受信 in-process（Cordis effect），子进程运行时
  是阶段 3。
* **审批拆进程**：`approval.0` 仍是 hub 进程内单元；`unit://` 抽象已就绪，拆进程
  时调用方无需改。
* **projects/tasks 全量事务化**：SQLite 后端已覆盖 eventlog/memory/counters，
  项目/任务域仍是 JSON（原子写，但非跨文件事务）。
* **OpenTelemetry / 告警内置**：Prometheus 文本 + webhook 已可用，OTel 导出未做。
* **worker LLM usage 汇总**：hub 侧 chat/agent-chat 已持久化；worker 进程内的
  usage 目前只在其本地 runtime，未回传 hub。
* **大规模调度**：单 hub，租约语义优先于吞吐。
* **操作员 shell 的加固与 pi Posture B**：operator shell 仍不进审批、模型可见原始
  stdout；pi 工具调用挂 SFO 审批（Posture B）与 pi 计费未排期。
* **多话题存储扩容**：仍为 JSON 整文件重写；未做分片/增量持久化或跨标签页
  独立 active 话题。

---


---

## 14. 实现补充与已知偏差（落地时）

1. **Worker 自注册**：supervisor 先 `unit.allocate` 再拉起进程；worker 启动后用
   `unit.addresses` 取回地址并绑定，随后 `unit.register`。因此 unit 的地址由
   hub 分配，进程只负责监听，跨设备时地址里的 host 由 `advertise_host` 决定。
2. **快速退出**：worker 可能在 supervisor 的 200ms 轮询前就 register→finish→exit。
   hub 在 `unit.register` 时 `note_online`，spawn 不再误判超时。
3. **非幂等动作去重**：RPC 重试复用 `Envelope.id`，hub 合并 in-flight 请求并缓存
   结果，避免 `agent.spawn` 被超时重试执行两次。
4. **Replacement 绑定**：`supervisor.restart` 在拉起新进程前把 agent 的 `unit_id`
   改成新 work_id，使 worker 的 `agent.register` 复用同一 roster 记录。
5. **项目级评审**：planner 的最后一个 "评审" 任务没有任务内产物；reviewer 会检查
   兄弟任务是否都已关闭，若是则按项目工作区做整体验收，而不是误判 blocked。
6. **演示规则**：`demo` 只是替操作员预置一组项目范围内的 allow 规则
   （fs.read/list/write、无害 shell、agent.spawn、project.update、data.*），
   不是绕过审批；项目外写入仍是 pending，等待人工。
7. **MockBrain 是开环规划的，但失败会终止/打回，不伪装成功**：它按角色/步数
   决定动作，不解析工具返回值来做“自由决策”（避免把演示写成假智能）。S4/S5
   之后，coder 的自检（`shell.exec`）失败会终止任务，reviewer 读取产物
   （`fs.read`）失败会写失败备注并把任务退回 `todo`、以 blocked 结束，
   不会把失败判成“通过”。真实模型用 `LLMBrain`，动作协议是 JSON tool call。
8. **Chat 助手**：`mock` provider 下是确定性意图（状态/建项目/审批/帮助）；
   其他 provider 走 operator 工具循环（上限见 §6.4 与 `operator.*` 配置），
   实时状态放进 system prompt；工具调用不进审批，但写 `operator.action` 审计。
9. **Web**：SSE 断线按 `since` 续传；首屏先取 `/api/state` 快照再连 SSE（快照前
   丢弃 `chat.*`）；静态页支持 `?no-sse=1` 快照模式（截图/测试用）。
10. **测试目录**：IPC socket 受 ~100 字节路径限制，集成测试把 state_dir 放在
    浅层临时目录；正常仓库路径 `<repo>/.stackflowos/run` 足够短。
11. **Agent 对话是 hub 侧会话**：`session/agent_chat.py` 让已结束的 Agent 仍可被
    对话调用；工具经合成 unit principal 走同一作用域/审批路径，但不运行在独立
    worker 进程里。若要“每轮对话一个进程”的强隔离，是后续独立设计。
12. **操作员工具与 Shell 的落地细节**：`OperatorTools._shell_exec` 的 cwd 限定在
    仓库根内、超时/取消杀进程组、stdout/stderr 各按配置封顶、密钥环境变量剔除，
    日志写 `<repo>/logs/operator/<date>.log`；`operator.action` 记录脱敏/截断后的
    参数与结果。模型回灌看到的 stdout 是原始输出（截断后），不经过审计脱敏——
    这是 `docs/known-limitations.md` 第 6 条登记的现状。
13. **`event.query` 的零时间戳/空游标**：`since_ts=0`/`until_ts=0` 视为未设置；
    无有效 `since` 且无正时间边界时，`event.query`（Agent 工具与操作员工具一致）
    传 `latest=true`，hub 返回最近 N 条（旧→新）；`since>0` 仍保持增量语义；
    两者都支持过滤参数。
14. **进程回收、清理与生命周期**：supervisor watchdog 周期调用 `reap_exited()`
    （即使 `task_timeout_s<=0` 也运行），回收自然退出的 worker 并关闭日志 fd；
    `prune_finished(keep_days=...)` 清理超期终态 roster；启动时清理过期 `tmp/`；
    `unit.allocate` 用 `fresh_work_id()` 跳过历史 id；归档/删除/完成项目通过
    `notify_project_closed` 停 pi 进程（删除时在清 workspace 前）。
15. **备份覆盖**：`_INCLUDE_ENTRIES` 含 `config.json/state/projects/events/
    agent-context.db(-wal|-shm)/pi`，排除 `run/tmp/logs/backups`；仓库根
    `logs/operator/` 不在归档内。`restore` 整树替换 state，`force` 先自动备份；
    归档位于 state 内时通过 hardlink 保留。`deploy/` 提供每日 backup timer。
16. **多话题持久化**：`chat.json` v2 只写 `threads` + `active_thread_id`（紧凑 JSON，
    无顶层镜像）；每话题 200 条、总话题软上限 100（自动兜底 +1）；损坏文件隔离为
    `chat.json.corrupt-<ts>`；旧 v1/带镜像旧 v2 可迁移；>4000 字当前用户消息只注入
    一次；>8000 字输入在 `send_user` 截断。
17. **健康检查口径**：attached 项目缺骨架只 `warn`，`fix` 不再建议对已有目录运行
    scaffold；`agents.active` 只统计仍阻塞开放任务的 blocked Agent。
18. **权限视图**：`permission_view._capability_matrix` 把 `capability="*"` 规则计入
    每个能力行；规则 `scope` 在输出前脱敏（匹配仍用 raw），见第 10 条限制。


## 15. 可选子系统扩展（更新于 2026-12-17）

hub 是组合根，但不再为每个新能力加分支。`stackflowos/extensions.py` 按顺序
import 下列模块并调用 `build(app)`：

```
capabilities → skills → plugins → mcp → units.control → ai.llm_api →
agents.extension → pi_agent.api → autonomy → security.sessions → security.control →
observability.metrics → observability.notifications → observability.backup →
transport.discovery → cluster.standby（模块当前不存在时静默跳过；冷备锁逻辑在 App）
```

扩展对象可实现的契约（全部可选）：

| 成员 | 语义 |
|---|---|
| `name` | 稳定标识 |
| `async start()/stop()` | 核心服务就绪后启动，逆序停止 |
| `units()` | 贡献/覆盖 `/api/units` 描述符（同 `unit_id` 覆盖核心单元） |
| `routes()` | `[("GET", r"/api/...", handler)]`，handler 为 `async (match, query, body)` |
| `capabilities(kind)` | 能力目录条目（带 provider/available） |
| `health()` | 进入 `/api/health.extensions` |
| `async on_config(config)` | 配置热更新后重扫/重连/重建 |
| `async on_project_closed(project_id, reason)` | 项目归档/删除/完成时释放项目级资源（pi 进程等） |

失败隔离：`build/start/on_config/on_project_closed` 抛异常只记录日志并跳过，不会阻止 hub 启动；
缺失的可选模块静默跳过。非 JSON 响应使用 `web/api.py::WebReply`（Prometheus、
Set-Cookie）；请求认证角色通过 `web/api.py::current_auth()` 读取，不信任请求头。

关键实现：

* **单元控制**（`units/control.py`）：真实探针（eventlog 可写、provider 配置、
  scheduler tick、SSE 连接等）+ 迟滞（2 失败 degraded、3 failed、2 成功恢复），
  状态变化统一 `unit.state_changed`；`/api/units/{id}` 给出描述符、requires/wants
  依赖图、最近 20 条状态事件与描述符声明的 actions。服务单元仍是 in-process，
  不伪造 pid/地址；`UnitClient`/`unit://` 提供 inproc 与 NNG 同一接口。
* **能力目录**（`capabilities.py`）：`tool.0` 的 `TOOLS` 注册为目录条目，skill/
  plugin/MCP provider 通过扩展聚合；`available` 由 provider 单元状态单向推导，
  不另存副本；`capability.call` RPC 桥接 worker 与 hub 侧审批。
* **LLM**（`ai/`）：provider 抽象支持 OpenAI/Anthropic/Gemini 原生工具调用与流式；
  Router 负责角色路由/降级/熔断；`telemetry.py` 持久化 usage/cost；`limits.py`
  做 RPM/TPM/并发/项目预算；`context.py` 做窗口裁剪。
* **安全**（`security/`）：TLS + 单次 launch token + control socket（0600/
  `SO_PEERCRED`）+ 服务端会话表/角色；`sandbox.py` Landlock/bwrap；`util/net.py`
  固定 IP fetch；`operator._audit` 脱敏；`plugin_audit.py` 记录高危插件权限声明
  （仅审计）。
* **权限可见性**（`permission_view.py`）：只读投影角色/工具、默认策略、规则相关性、
  待审批与 Agent 摘要；`GET /api/permissions`；不改变 `PolicyEngine` 判定。
* **pi Agent**（`pi_agent/`）：`PiRuntime` 进程池/会话续接、`bridge.py` 审计投影、
  `api.py` 路由与 `pi.0` 单元；Posture A（只审计、不进审批）；项目关闭时停进程。
* **存储/分布式**（`l2/`、`storage/`、`transport/`）：事件 gzip 轮转 + 跨归档回放；
  SQLite backend（WAL）与迁移 CLI；租约 fencing + 时钟偏移；mDNS 发现；
  可选 pyzmq bridge；`deploy/` 提供容器/systemd。
* **可观测性**（`observability/`）：Prometheus `/api/metrics`、webhook 通知、
  tar.gz 备份（含 `agent-context.db` 与 `pi/`，排除 `run/tmp/logs/backups`；`tmp/`
  由 `cleanup_scratch` 清理）/安全恢复/事件导出、日志 RotatingFileHandler；
  `deploy/stackflowos-backup.service/.timer` 提供每日备份。
* **自治**（`autonomy/`）：`autonomy.0` 周期巡检（只读 findings）→ 配额/冷却内
  建任务与派工 → 在人类预授权围栏内逐条代理审批（`mode=once`，
  `decided_by="autonomy:guardian"`）。总闸 `enabled`、派工/审批各自独立模式；
  默认全关，删除/系统/项目管理类能力永不自动批准；状态在
  `state/autonomy.json`，每一步写 `autonomy.*` 事件。详见 `docs/autonomy.md`。

完整 API 与残余风险：`docs/team-plan.md`、`docs/review-response.md`、
`docs/team/*.md`。
