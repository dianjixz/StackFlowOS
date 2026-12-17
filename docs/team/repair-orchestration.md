# 编排/认领生命周期修复交接（task-2）

> 负责人：orchestration。分支 `feat/chat-rolling-summary`，基线 `52f3f24`。
> 范围：`projects/store.py`、`agents/runner.py`、`agents/supervisor.py`、`app.py`、
> `tests/*`、`README.md`、本文件。未修改 `ai/**`、`security/**`、`agents/roles.py`、
> `agents/tools.py`、`webui/**`、`pi_agent/**`、`session/chat.py`、`docs/architecture.md`。
> 未做任何 git 写操作。

## 1. 改动文件

| 文件 | 改动 |
|---|---|
| `stackflowos/projects/store.py` | `task_claim`：`todo` 一律可认领并接管残留旧 `assignee`；`doing` 仍报 `CLAIM_CONFLICT`，`review/blocked` 不可直接认领。`task_update`：进入/重置 `todo` 时释放认领（`assignee`、`started_at`、`finished_at`、`error`），同一 patch 显式给出的 `assignee`/`error` 优先。`claim` 清理旧 `error/finished_at`，事件带 `previous_assignee`。 |
| `stackflowos/agents/runner.py` | `_claim`：`todo` 认领；`doing` 校验归属（自己可续跑、无主则绑定、他人则 `CLAIM_CONFLICT`）；`blocked` 重派时先 `blocked→todo` 再认领；`review/done` 不认领。`_finish`：`killed` 释放任务回 `todo`。 |
| `stackflowos/agents/supervisor.py` | 新增 `_fresh_work_id`（跳过 roster/`_addresses`/`_procs` 中已有 unit id，修复重启后 allocator 从 0 复用历史 id）；新增 `reconcile_stale()`（启动时把无活 unit 的 `spawning/idle/working/waiting` 标 `dead` + `STALE_ROSTER`，保留 `done/failed/blocked/queued`）；`register` 不再复活终态历史记录。 |
| `stackflowos/app.py` | 启动时调用 `_reconcile_stale_agents()`（清理过期 roster、释放其 `doing/review` 任务、过期 lead 标记项目 degraded）；新增 `_release_task_for_agent` 统一回收；`_unit_release`/`_agent_kill`/failure-domain kill/offline 均释放未完成任务；`_agent_register` 修复 lead 提前 return 导致 `degraded` 永不清除，并清掉旧 `error`。 |
| `tests/test_projects.py` | todo 释放/重认领、blocked 保留 assignee、脏 `todo+assignee` 接管、磁盘脏数据接管、显式 patch 优先、`done` 终态等 6 个回归。 |
| `tests/test_store_cow.py` | 非法 patch 保持已认领任务不变；`todo` 释放的写盘失败回滚与重试落盘。 |
| `tests/test_agent_runner.py` | killed 释放任务、blocked 重派先回 todo、doing 被他人持有报 `CLAIM_CONFLICT`、doing 无主绑定。 |
| `tests/test_rpc_scope.py` | RPC 层：review 打回→新 worker claim、脏 todo 接管、blocked→todo→claim 链路、operator kill 释放 doing 任务、operator 重拉 lead（含 degraded 清除与事件）。 |
| `tests/test_agent_queue.py` | 重启后 allocator 从 0 起仍分配新 `lead.2`/新 agent；`reconcile_stale` 只回收非终态、保留历史与 queued；回收 unit id 不复活 dead 记录。 |
| `tests/test_integration.py` | 真 App 启动：过期 roster 回收并释放 `doing` 任务；`POST /api/agents {"role":"lead"}` 重拉 lead、旧记录保留、worker register 清 degraded。 |
| `README.md` | 仅补「任务认领与重派」「主管重拉」一小节。 |

## 2. 根因与修法

### 2.1 打回/重置 todo 不释放认领（p-3 t-23 的直接原因）

旧逻辑 `task_claim` 只要 `task.assignee` 非空就 `Conflict`；`task_update` 改
`status=todo` 不清 `assignee`；reviewer 打回只改状态。于是一条 `todo + assignee=旧
coder` 的任务让后续 coder-12/13/14/15 全部 0 步 `CLAIM_CONFLICT`。

修法：

- 进入/重置 `todo` 自动清 `assignee/started_at/finished_at/error`（显式 patch 优先）；
- `task_claim` 对 `todo` 一概可接管（写 `previous_assignee` 事件字段），`doing` 仍拒绝；
- 已被历史脏数据卡住的 `todo+assignee` 无需手工洗数据，新 worker 首次认领即接管。

语义定案：`blocked` 保留失败者 `assignee+error` 供审计；重派走 `blocked→todo` 释放；
`done` 为终态不可回退。`doing` 任务不可抢占。

### 2.2 doing 任务被新 worker 静默并行

旧 `runner._claim` 只在 `status==todo` 时调用 claim，`doing` 直接放行，可能两个 worker
同时跑同一任务。现在 `doing`：同 agent 可续跑；无 assignee 则绑定自己；属他人则
`CLAIM_CONFLICT` 终止。

### 2.3 终态清理缺口

- **runner killed（步间 kill）**：旧逻辑只记 agent dead，任务停在 `doing+旧 assignee`。
  现在 `_finish(..., "killed")` 释放任务回 `todo`。
- **unit.kill 取消（CancelledError）/ 进程未调 agent.finish 就退出 / paused 进程退出**：
  runner 不走 `_finish`。现在 `app._unit_release` 在把 agent 标 dead 后调用
  `_release_task_for_agent` 释放其 `doing/review` 任务；正常 `done/blocked/failed` 已终态，
  不会误伤任务。
- **operator kill / failure-domain kill**：`_agent_kill` 与 `_kill_unit_supervisor` 同样释放。
- **unit offline**：沿用既有行为（doing/review→todo），改用统一 helper（不碰他人任务）。
- **hub 崩溃/重启遗留 `working` 等行**：新增 `reconcile_stale` + App 启动回收，
  释放任务并标 `dead/STALE_ROSTER`；`queued` 保留给 `resume_queue`；历史终态不变。

### 2.4 主管重拉 lead 的真实 bug（allocator 重启复用历史 unit_id）

**实证（修复前）**：模拟旧 hub 留下 `agent-lead-1`（`unit_id=lead.1`, `status=failed`），
新 hub 的 `AddressAllocator` 从 0 起，`spawn("lead","p-3")` 得到 `lead.1`；
`supervisor.register` 按 `unit_id` 去重直接命中旧记录：

```
old: agent-lead-1 lead.1 failed
spawned: agent-lead-1 lead.1 failed p-3 None     # 复用了历史记录，status/身份错乱
roster count: 1
```

真实 `p-3` 持久化 roster 中确有 `agent-lead-1/lead.1/failed` 与
`agent-lead-2/lead.3/dead`；`POST /api/agents {"role":"lead","project_id":"p-3"}` 虽不被
拒绝，但 worker/API 会撞上旧记录。另 `_agent_register` 在命中预建 roster 行后提前
`return`，导致 `project.degraded` 永不清除（死代码路径）。

**修法**：

1. `supervisor._fresh_work_id`：分配时跳过 roster、`_addresses`、`_procs` 已有的 unit id
   （`spawn`、`restart`、队列 drain 全部走它）；
2. `reconcile_stale()` + App 启动调用：清掉上一进程的非终态 roster，释放任务，历史
   终态记录原样保留；
3. `register` 不再复活终态历史行；`_agent_register` 优先匹配非终态行；
4. lead register 公共路径清除项目 `degraded`（`projects.update` 会写 `project.updated`
   事件，含 `degraded=false`）。

**修复后实证**（同一复现脚本）：

```
old: agent-lead-1 lead.1 failed
spawned: agent-lead-2 lead.2 idle p-3 None
roster count: 2          # 旧记录保留
```

**真实 p-3 状态副本演练**（复制 `.stackflowos/state/{projects,agents}.json` 到临时目录，
不碰真实状态；patch 掉进程启动只验证编排）：

```
p-3 before: review degraded= False
t-23 before: todo agent-coder-11 error? True
blocked before: 8 [t-17/t-19/t-20 ...]
lead history before: [agent-lead-1 lead.1 failed, agent-lead-2 lead.3 dead]
spawned lead: agent-lead-3 lead.2 idle p-3
lead history after: 旧两条保留 + agent-lead-3 lead.2 idle
t-23 claimed: doing agent-coder-12 error? False
t-16 reset: todo None None
t-16 claimed: doing agent-coder-13
```

## 3. 测试命令与结果

```bash
python3 -m pytest -q \
  tests/test_projects.py tests/test_store_cow.py tests/test_agent_runner.py \
  tests/test_rpc_scope.py tests/test_task_deps.py tests/test_integration.py \
  tests/test_agent_queue.py tests/test_project_scope.py
# => 141 passed, 113 subtests passed in 20.42s（多次完整复跑均全绿）

python3 -m pytest -q tests/test_supervisor.py tests/test_agent_extension.py tests/test_agent_limits.py
# => 37 passed

python3 -m pytest -q tests/test_event_trust.py tests/test_project_admin.py \
  tests/test_project_onboarding_app.py tests/test_app_startup_queue.py \
  tests/test_failure.py tests/test_failure_history_bound.py tests/test_autonomy_loop.py
# => 50 passed, 14 subtests passed

python3 -m pytest -q tests/test_integration.py    # 单独复跑
# => 10 passed in 13.96s
```

新增回归覆盖：打回 todo 后新 worker claim；脏 `todo+assignee` 接管（含磁盘 reload）；
blocked→todo→claim（store / RPC / runner 三层）；doing 仍被拒；显式 patch 优先；
killed/离线/过期 roster 释放任务；历史 lead.1 存在时重拉得到新 work_id 与新 agent 记录；
`POST /api/agents` 重拉 lead 与 degraded 清除。

## 4. 上线后 lead 如何重派（操作路径）

- **先重启 hub** 使本修复生效：启动时自动把上一进程遗留的非终态 roster 标
  `dead/STALE_ROSTER`，其 `doing/review` 任务回到 `todo`。历史 `dead/failed/blocked`
  记录不变。
- **重新拉起 lead**：`POST /api/agents {"role":"lead","project_id":"p-3"}`（或 CLI/操作员
  助手等价动作）。历史 lead 记录不会阻断；新 lead 获得新 agent 记录与 unit id，注册后
  自动清 `degraded`。若原项目已 `degraded=true`，重启后的新 lead 注册即可恢复。
- **t-23（todo + 旧 assignee）**：无需手工清洗。lead 可直接派 coder；新 worker 认领时
  自动接管旧 `assignee` 并清除旧错误（也可先 `task.update {"status":"todo"}` 显式释放）。
- **8 个 blocked 任务**：lead 先 `task.update {"status":"todo"}`（自动清 assignee/error），
  再 `agent.spawn` 对应角色；若直接对 blocked 任务派工，runner 会先 `blocked→todo` 再
  认领。完成后 runner 将任务置 `review`，再由 reviewer/lead 推进。
- **CLI/工具**：`task.update` 的 `status=todo` 语义与工具描述一致（`agents/tools.py`
  已由 agent-runtime 更新），lead 无需改派工参数。

## 5. 残余风险与交接

1. **`done → todo` 未开放**：`models.py::ALLOWED_TASK_TRANSITIONS` 将 `done` 设为终态，
   现有测试 `test_illegal_transitions` 明确要求 `done→todo` 抛 `ValidationError`，且
   `models.py` 不在本任务写域。当前语义：`done` 任务如需返工应新建任务；`review →
   todo`（打回）与 `blocked/doing → todo` 均正常释放认领。若产品要求 done 可回退，需要
   lead 授权改 `models.py` 并同步状态机测试/文档。
2. **多 lead 不互斥**：没有"每项目仅一个活跃 lead"的强制（未发现既有活跃判断可沿用）。
   修复后历史记录不再阻断重拉，但 operator 重复派工仍可能产生两个活跃 lead；如需互斥
   建议后续加项目级 lead lease（`project:<id>:lead`）。
3. **`docs/architecture.md` §7 的 claim 句仍写"只有 todo 且无 assignee 才能被认领"**：
   按 lead 协调未改 architecture.md，建议 owner 同步为"todo 一律可认领，作废的
   assignee 被接管；doing 不可抢占"。
4. **`register` 防御分支**：当有人显式用已死历史记录的 unit_id 直接 `register` 时，会把
   旧记录的 `unit_id` 置空再建新行；正常 `spawn` 路径已通过 `_fresh_work_id` 避开，
   历史记录不会被改写。
5. **runner `paused`**：runner 单测语义仍是 paused 时任务暂留 `doing`；真实 worker 在
   pause 后退出，`_unit_release` 会释放任务回 `todo`，不会卡死。
6. **集成测试时序**：`test_integration.py` 依赖真实 worker 启动时序；在多个 teammate
   并行跑重型测试时曾观察到 `test_failure_domain_resets_dead_worker` 一次瞬时失败，
   单独运行与两次完整复跑均通过，属负载时序抖动而非逻辑回归。
