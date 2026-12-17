# 已知限制（代码证据版）

本文记录 StackFlowOS **当前实现**里确认保留的架构限制：每条都给出代码位置、影响、
缓解方式和是否在计划内。目的是让 README、self-hosting、operations 与各工作流交付
文档对"系统现在到底是什么样"只有一套说法。

阅读约定：

- 证据写成 `路径::符号`（类/函数/常量/模块文档），行号会随重构漂移，符号更稳定；
  需要精确行号时再 `grep -n` 定位。
- 只有能在代码里找到调用点或测试的能力，才写成"已接线/已实现"；找不到就说"未接线"。
- 标注"相关代码/测试路径"的条目，表示该处正在演进：以路径里的当前实现为准，不要
  从本条反推"没有"。
- 与本文冲突的旧表述一律以本文 + 代码为准；改代码时请在同一个改动里更新本文。

核实基线：**2026-12-17 修复轮之后**的工作区（分支 `feat/chat-rolling-summary`；
修复前 HEAD 为 `364135b`，本轮并行修复的最终 HEAD 与全量 pytest 精确结果见
`docs/worklog.md` 当日记录）。本轮已复核并更新：多话题边界、operator shell、
pi 生命周期、attached-rw/健康检查、审批超时可见性、备份覆盖、清理与回收；
不再沿用的旧基线数字与旧结论已删除或改写。

总览：

| # | 限制 | 是否计划内 |
|---|---|---|
| 1 | 单 hub：单点 + 冷备等锁，无选主/复制/分片 | 否（"多 hub 强一致"仅长期项，无排期） |
| 2 | worker/操作员助手同 OS 用户；沙箱是可选的 Landlock/bwrap，不是容器 | 部分（独立 uid/容器是 Phase 5，无排期） |
| 3 | 审批与插件在 hub 同进程；插件 manifest permissions 声明不强制 | 审批拆进程是长期项；插件权限强制不计划 |
| 4 | 多用户会话在内存、hub 重启需重新登录、长期 Bearer | 否（有意取舍） |
| 5 | projects/tasks 仍是 JSON 无事务；JSON 与 SQLite 不双写；fencing 尽力而为；租约只有 TTL+fencing | 部分（projects/tasks 事务化是长期项） |
| 6 | 操作员助手 `shell.exec` 不进审批：模型可见原始 stdout，同 uid 文件边界；凭据脱敏/命令放行按用户决定暂不收紧 | 否（有意信任选择） |
| 7 | pi Agent 是 Posture A：工具只审计不进审批；首屏 `GET /api/pi/state` 会拉起进程 | 部分（Phase 3 审批桥未排期） |
| 8 | 多话题对话边界：create 硬上限 100（兜底可超）、每话题 200 条、chat.json 整文件重写、`active` 全局、损坏隔离 | 否（当前取舍） |
| 9 | attached-rw / workspace_git / 接入目录骨架：不隐式写骨架，缺骨架只 warn；git 隔离仅显式开启 | 否（有意的目录保护） |
| 10 | 权限视图是启发式展示，不是策略求解器 | 否（只读投影） |
| 11 | 自治与历史 roster：失败聚合读历史终态、保留期/窗口边界；默认全关 | 否（默认关闭 + 围栏） |
| 12 | 备份不是一致性快照；覆盖 config/state/projects/events/agent-context.db/pi，排除 run/tmp/logs/backups | 否 |
| 13 | chat/agent chat/pi 的 delta 是临时事件，不可回放 | 否（设计取舍） |
| 14 | 无 OTel 导出、指标重启归零；通知尽力而为 | OTel 是长期项；指标/通知模型保留 |
| 15 | 沙箱/组播/pyzmq/真实 LLM/IPv6/openssl/git 等在默认测试里 skip；沙箱仅 Linux | 部分（测试基础设施在补） |
| 16 | 前端：i18n 覆盖主路径、单可见流、依赖图固定布局、移动端未真机测试、行为级测试有限 | 否（当前前端取舍） |

---

## 1. 单 hub：单点 + 冷备等锁，无选主/复制/分片

**限制**：一个状态目录同时只有一个 active hub。`cluster.standby=true`（或
`hub --standby`）让第二个进程轮询状态目录里的 `run/hub.lock`（POSIX `flock`），
活动 hub 退出后接管；没有 quorum、没有日志/状态复制、没有 leader 选举、没有分片。
等待逻辑在 `App` 内，不是独立集群服务。

**影响**：

- hub 进程或主机故障 = 全系统不可用，直到冷备完成启动（数秒级不可用窗口）；
- active 只是挂起（SIGSTOP、VM freeze、网络分区）时，冷备无法判断"死亡"，会一直等锁；
- 状态目录必须是两个进程都能访问的同一路径（同机/同卷），跨机复制只能靠外部存储；
- 没有跨 hub 多写一致性，所有写者都假设自己是唯一 writer；绕过锁并发写会损坏 JSON
  状态并产生重复 `seq`。

**现状证据**：

- `stackflowos/app.py::App._acquire_hub_lock` —— 打开 `run/hub.lock`，`fcntl.flock`
  非阻塞尝试；`cluster.standby` 时按 `cluster.standby_poll_s`（默认 2s）轮询等待并写
  `sys.standby.promoted`，否则直接报"另一个 hub 正在使用状态目录"。
- `stackflowos/app.py::App._release_hub_lock` —— 进程退出/关闭时释放锁（内核在进程
  死亡时也会释放，残留锁文件无害）。
- `stackflowos/config.py::ClusterCfg` —— `standby: bool = False`、
  `standby_poll_s: float = 2.0`，注释写明"no quorum, single shared state dir"。
- `stackflowos/extensions.py::EXTENSION_MODULES` 里仍列有
  `stackflowos.cluster.standby`，但该模块当前不存在（加载器静默跳过）；实际锁与
  等待逻辑在 `app.py`，不要按"有独立 standby 扩展"理解。
- `docs/team/dist.md` §7 冷备语义 —— 与代码一致（同状态目录第二进程、非 Raft）。

**缓解**：

- 同状态目录冷备 + 外部进程监控（systemd `Restart=always` 或等价；见 `deploy/README.md`）；
- 定期备份（见第 12 条），把恢复时间目标写进运维流程；
- 维护窗口执行升级/迁移，不把冷备当 HA（active 挂起场景需要人工介入）；
- 需要水平扩展时，先在外部做状态目录单写约束，再考虑多 hub 设计。

**是否计划内**：否。当前形态就是冷备；README 的长期项里列了"多 hub 强一致"
（[README.md](../README.md) "边界与已知限制"），没有排期。

---

## 2. worker/操作员助手同 OS 用户；沙箱为可选 Landlock/bwrap，不是容器

**限制**：

- worker 由 hub 以**当前 OS 用户**身份启动，没有 uid/gid 切换；
- `security.sandbox` 默认 `off`；开启后 Landlock 只限制**文件写**（ABI≥4 时含 TCP
  bind/connect），不处理 UDP、信号、`/proc`、调试等；
- bwrap 需要可用的非特权 user namespace，探测失败会明确降级 `unsandboxed`；
- 目前只有 Linux 有这两个后端；
- 在 hub 进程内执行的 Agent 对话工具（`session/agent_chat.py`）与操作员助手工具
  不经过 worker 进程级沙箱；`shell.exec` 会走 `wrap_shell_command`，但文件类工具只靠
  hub 侧路径策略与审批约束。

**影响**：恶意或幻觉的 worker/助手在同 uid 下仍能读状态目录、给 hub/其它 worker 发
信号、访问 `.stackflowos` 数据、使用 UDP 或读取进程信息；`sandbox=off` 时文件边界只靠
hub 侧路径策略与审批。接不可信设备/多租户时，这不是安全隔离边界。

**现状证据**：

- `stackflowos/agents/supervisor.py::AgentSupervisor._launch` —— 构造
  `subprocess` 的 `kwargs` 只有 `cwd/env/stdio/start_new_session`，没有
  `user`/`group`/`preexec` 切换身份。
- `stackflowos/units/worker.py::run_worker` —— 启动时调用
  `apply_process_sandbox(...)`；失败只告警，worker 继续以 `unsandboxed` 运行。
- `stackflowos/agents/sandbox.py::apply_process_sandbox` /
  `::wrap_shell_command` —— `security.sandbox=off` 时 no-op；模块缺失/应用失败都
  fail-open，并在返回值和日志里带 `status`/`reason`。`stackflowos/agents/tools.py`
  的 `shell.exec` 与 `stackflowos/session/operator.py::_shell_exec` 都调用
  `wrap_shell_command`。
- `stackflowos/security/sandbox.py` —— 模块文档写明 Landlock 规则只处理写
  （read/execute 始终放行）、ABI≥4 才 deny TCP、UDP 不在覆盖范围；
  `detect_landlock()` 对非 Linux 直接返回不可用；`detect_bwrap()` 做功能性探测，
  `build_command()` 无法隔离时返回原 argv 并标 `unsandboxed`；`audit_startup()`
  在启动时输出能力矩阵，降级时写 `sandbox.unsandboxed` 审计事件。

**缓解**：生产环境显式开 `security.sandbox=auto|landlock|bwrap`，并看
`sandbox.capabilities`/`sandbox.unsandboxed` 事件与 `/api/health`；不可信设备/多租户
用独立 OS 用户或容器（README 把独立 uid/容器列在 Phase 5）；不要依赖沙箱限制网络
（UDP 不在 Landlock 范围）。

**是否计划内**：部分。独立 uid/容器是 Phase 5、无排期；Landlock 的覆盖范围是内核
能力边界，属于保留限制；仅 Linux 沙箱保留。

---

## 3. 审批与插件在 hub 同进程；插件 permissions 声明不强制

**限制**：

- 审批是 hub 进程内的 `ApprovalBroker`：请求、策略判断、等待/超时、发放 grant 都在
  hub 里完成，没有独立审批进程；
- 插件是 **trusted in-process**：`runtime` 只接受 `in_process`，`importlib` 在 hub
  进程里加载并执行 `apply(ctx, provides)`；
- manifest 的 `permissions` 是声明式元数据，不参与能力裁剪或权限强制；加载时会把
  高危声明打 WARNING 并记 `security.plugin_permissions` 事件（`enforced: false`），
  这只是让缺口可见，不是授权边界；
- 审批超时按拒绝处理（fail closed）。本轮把超时**可见性**补齐了：
  `approval.timeout` 事件进入默认通知事件列表，`GET /api/approvals` 返回最近
  `timeouts`（`timeout_queue(20)`），审批屏顶部显示超时横幅并在 SSE 收到
  `approval.timeout` 时弹 toast；但仍然没有自动改派给其它审批人、升级审批层级或
  外呼升级机制。

**影响**：审批逻辑或插件代码崩溃/被攻破会直接影响 hub；插件以 hub 进程权限运行
（文件、网络、状态目录、其它服务 API 全可见）；把 `permissions` 当成安全边界是
危险的；操作员长时间不在线时高风险任务停在 pending，超时后失败——现在至少会留下
事件、通知与界面提示，而不是静默消失。

**现状证据**：

- `stackflowos/app.py::App.__init__` —— `self.approvals = ApprovalBroker(...)`，与
  eventlog/policy 同进程构造；`stackflowos/security/approvals.py::ApprovalBroker`
  的模块文档描述 request/decide/claim/use 流程与"过期为拒绝"。
- `stackflowos/security/approvals.py::ApprovalBroker._record_timeout` /
  `::ApprovalBroker.timeout_queue` —— 超时 = 拒绝；`approval.timeout` 事件 + 有界
  队列是升级线索，hook 不能批准请求。
- `stackflowos/config.py::ObservabilityCfg.notify_events` —— 默认订阅
  `approval.requested`、`approval.expired`、`approval.timeout`、
  `failure.detected`、`agent.failed`、`sys.booted`、`sys.shutdown`。
- `stackflowos/web/api.py::WebAPI.approvals_list` —— 返回 `approvals` 与
  `timeouts`；`webui/src/state/store.ts::applyEvent`（`approval.timeout` toast）与
  `webui/src/screens/approvals/index.tsx`（超时横幅）。
- `stackflowos/plugins/__init__.py` —— 模块文档 "Only trusted, in-process plugins are
  supported"；`validate_manifest()` 对 `runtime != "in_process"` 直接报错；
  `PluginLoader._load_module()` 用 `importlib.util.spec_from_file_location` /
  `exec_module` 在 hub 内执行。
- `stackflowos/security/plugin_audit.py::high_risk_permissions` 与
  `::PluginPermissionAuditor` —— 高危声明只记 WARNING + `security.plugin_permissions`
  事件（`enforced: false`）；测试见 `tests/test_units_plugins.py`。

**缓解**：只加载可审计来源的插件；把"贡献工具"继续纳入审批与事件审计；高危插件
单独评估或放到 hub 之外；审批依赖人时在运维上保证值守；对外部工具调用保持默认
审批（不要用 `always` 规则换便利）；把 `approval.timeout` 的通知/webhook 接进值守
渠道。

**是否计划内**：是（长期）。README 长期项列了"审批拆进程、不受信插件子进程"；
无排期。插件 `permissions` 强制不在计划内——当前信任模型就是 trusted in-process。

---

## 4. 多用户会话在内存、hub 重启需重新登录、长期 Bearer

**限制**：浏览器会话表 `SessionManager` 是进程内字典，不落盘；launch token 与
cookie 签名密钥每个进程随机生成、只在内存；`config.web.users` 的账号是长期
`token_sha256`；`Authorization: Bearer`（含 base token）在 launch token 兑换后仍被
接受，供 CLI/测试使用。

**影响**：hub 重启后所有 cookie 失效，用户要重新打开带 `?token=` 的登录 URL；
无法保留"已登录设备"；`SFO_WEB_TOKEN`/users token 一旦泄露就长期有效，撤销只能改
配置并重启；多用户共享同一 hub 的会话上限（`web.session_max`，默认 32，满时新登录
503，不驱逐活会话）。

**现状证据**：

- `stackflowos/security/sessions.py::SessionManager` —— 模块文档与类文档写明
  "in-memory session table"；`self._sessions` 是进程内字典，无任何文件写入路径。
- `stackflowos/security/sessions.py::SessionsExtension` —— 暴露
  `/api/sessions`、`/api/sessions/rotate`、`DELETE /api/sessions/{id}`、
  `/api/logout`；响应只有会话元数据。
- `stackflowos/web/auth.py` 模块文档 —— "launch token and the cookie signing key are
  generated per process ... only ever live in memory"；`WebAuth.__init__` 的
  `launch_token or secrets.token_urlsafe(32)`；`ANONYMOUS_PATHS` 只含 `/healthz`。
- `stackflowos/web/auth.py::WebAuth.authenticate_bearer` /
  `::WebAuth._user_token_claims` 与 `stackflowos/config.py::WebCfg.users`、`::WebCfg.session_max`。
- `stackflowos/security/control.py` —— `sfo url` 通过同 uid、0600 的 control socket
  铸造一次性登录 URL；`web.launch_token_single_use` 默认 `true`。
- `docs/team/sec.md` §9.2/§9.3、`docs/security-fix-plan.md`（"Cookie 签名密钥只在
  内存：hub 重启后 Cookie 失效"）。

**缓解**：日常用 `sfo url` 生成一次性登录 URL；把 `SFO_WEB_TOKEN` 只当无 TTY 部署的
逃生门并定期轮换；远程访问必须 TLS（`web.tls_*`）；重启后重新走登录 URL；需要
持久会话/SSO 时引入外部 IdP 或持久 session 存储（当前代码没有）。

**是否计划内**：否（有意取舍，安全文档已记录）。持久会话是新产品能力，不在这轮
计划内。

---

## 5. projects/tasks 仍是 JSON 无事务；JSON 与 SQLite 不双写；fencing 尽力而为；租约只有 TTL+fencing

**限制**：

- projects/tasks 域保存在 `<state>/state/projects.json`：整域读写、写临时文件后
  `os.replace` 原子替换，没有事务日志/回滚；`storage.backend=sqlite` 只接管
  eventlog/memory/`state/counters`，`ProjectStore` 的 backend 只用于 ID 计数器；
- JSON 与 SQLite **不双写**：切换要显式 `python -m stackflowos.storage.migrate`，
  迁移后两边会随写入继续分叉；backend 写失败会回退 JSON（WARNING）；
  `--include-projects` 只是把 `state/projects.json` 复制成 `state/projects` 的 KV 值
  "for a future migration"，**运行期不读 SQLite 里的 projects 副本**（operations 旧
  文里"连项目/任务域一起搬"的说法已修正）；
- `agent-context.db` 实际路径是 `<state>/agent-context.db`（不是 `state/` 下），与
  `state/stackflowos.db` 是两个文件，跨库没有事务（上下文写入失败只记 warning，不
  阻断 agent）；agent 上下文只保证"同一 agent id 的对话可续"，不保证跨 agent 共享；
  压缩摘要是模型写的，可能丢细节（原文行仍在库里）；
- fencing token 是"尽力持久化"：磁盘只读/写满时 token 继续递增但不落盘，重启后可能
  重复；health 暴露 `fencing.persisted`/`persist_failures`；
- 租约本体是 hub 进程内表，只有 TTL + 时钟偏移容忍 + fencing token + 可抢占，
  没有分布式共识。

**影响**：单 hub 单 loop 下整域替换是安全的，但多个 hub 同时写会互相覆盖；跨
project/task/事件的"事务"不存在：`ProjectStore` 先落盘再发事件，崩溃可能留下"已
落盘但事件未写"的窗口；迁移后读哪份数据取决于配置，JSON/SQLite 可能给出不同历史；
fencing 落盘失败后重启可能发放重复 token；hub 重启会丢掉所有 lease，持有者需要
重新 acquire。

**现状证据**：

- `stackflowos/projects/store.py` —— 模块文档写明 `projects.json` 布局、每次
  mutation 先持久化再发事件、copy-on-write update、**"store is not thread-safe by
  design; one asyncio loop"**；`ProjectStore.save()` 用 `write_json` 写整个域。
- `stackflowos/projects/store.py::ProjectStore`（backend 注释与
  `_read_counters`/`_write_counters`）—— 注释写明 backend **只用于 id counters**；
  backend 失败回退 `counter_path`。
- `stackflowos/storage/migrate.py` 模块文档 —— `projects.json` **默认不迁移**；
  `--include-projects` 只是把文件复制成 `state/projects` 的 KV 值"for a future
  migration"；运行期不读 SQLite 的 projects 副本。
- `stackflowos/storage/consistency.py` —— 只读分叉检查；文档明确 "nothing
  dual-writes"，检查迁移后/回退后的 JSON 与 SQLite 差异
  （`python -m stackflowos.storage.consistency --state-dir .stackflowos`，退出码 0/1/2）。
- `stackflowos/units/worker.py::_context_store` —— 默认路径
  `Path(cfg.paths.state_dir) / "agent-context.db"`；`stackflowos/agents/context.py::AgentContextStore`
  负责持久化与压缩；`stackflowos/config.py::AgentsCfg.context_backend` 默认 `sqlite`。
- `stackflowos/l2/leases.py` 模块文档与 `::LeaseManager.health` —— fencing token 的
  持久化是 best effort；`LeaseManager` 用内存字典维护租约，`fencing_path` 默认
  `<state>/state/lease_fencing.json`；`stackflowos/app.py::App.__init__` 已把
  `cluster.lease_fencing`/`lease_clock_skew_s` 接进配置。
- `docs/team/dist.md` §9.5/§9.6/§9.10 —— 与本条一致。

**缓解**：保持单 writer（冷备语义）；切换 SQLite 前后跑 `storage-migrate` 和
`storage.consistency`；把 `fencing.persisted=false` / `persist_failures>0` 接告警；
关键项目状态用备份/外部快照兜底；不要在多 hub 下共享同一个状态目录。

**是否计划内**：部分。README 长期项列了"projects/tasks 全量事务化"（无排期）；
"不双写 + 显式迁移"是设计选择，不做自动双写；TTL+fencing 的租约模型保留。

---

## 6. 操作员助手 `shell.exec`：不进审批，模型可见原始 stdout，同 uid 文件边界

**限制**：系统助手是操作员代理，其 `operator` 工具目录（项目/任务/Agent/单元/审批/
规则/配置/租约/文件）全部直接执行、不进审批队列；其中 `shell.exec` 是本轮明确
登记的现状：

- **白名单单命令**：`operator.shell_commands`（默认 `git/python3/pytest/ls/cat/grep/
  find/wc/head/tail/sed/pwd/rm`）按可执行文件 basename 匹配；拒绝 shell 控制符
  （`; && || | & ( ) < >`、`$(`、反引号）、危险命令模式（`sudo/su/curl/wget/ssh/
  scp/dd/mkfs`、`git push/reset --hard/clean -f`、`chmod 777` 等）；`rm` 目标必须落在
  仓库根/状态目录内；`cwd` 必须落在操作员工作区（仓库根）内；
- **进程与输出护栏**：默认超时 `operator.shell_timeout_s`（120s），受
  `security.shell_max_timeout_s`（默认 600s）与 `session/shell.py::MAX_TIMEOUT_S`
  双重上限约束；超时与停止本轮都会杀整个进程组；stdout/stderr 各按
  `operator.shell_max_output_bytes`（默认 64KB）封顶，超出计数后丢弃；子进程环境
  剔除密钥类变量（`*_TOKEN`/`*_KEY`/`PASSWORD` 等）；`security.allow_shell=false`
  时整体关闭；`security.sandbox` 非 off 时套用与 worker 相同的 landlock/bwrap 包装；
- **审计但不进审批**：每次调用写 `operator.action`（参数脱敏/截断），并存
  `<repo>/logs/operator/<date>.log`（stdout/stderr 只留尾部）；但**不会**经过
  `approval.0`，也不会在模型调用前征求确认。
- **默认无 OS 沙箱**：`security.sandbox` 默认 `off`，因此默认情况下它与 worker 一样
  直接以 hub 的 OS 用户运行；只有显式开启 `security.sandbox=auto|landlock|bwrap`
  时才会套用沙箱包装。

**边界与残余风险**：

- **模型能看到原始 stdout/stderr**：`shell.exec` 的返回结果（含 stdout/stderr，按上限
  截断）会 JSON 回灌给模型，再经 `operator.max_tool_result_chars`（默认 64KB）截断；
  审计/日志里的脱敏是**事后**的、按 key/正则的启发式，不改变模型看到的内容；
- **同 uid 文件可读**：`cwd` 限制在仓库根内，但命令参数不限于工作区；同 OS 用户可读
  的文件（例如 `~/.config/stackflowos/web.env`、其它目录）可以用白名单命令（`cat`、
  `python3`、`git` 等）读取并把内容送进模型上下文；`rm` 之外的文件修改命令也没有
  workspace 路径门禁；
- **白名单命令本身能力很强**：默认列表里的 `python3`、`git`、`sed`、`rm` 等足以执行
  任意代码或改动仓库文件；白名单只是"操作员意图"的粗粒度护栏，不是沙箱；
- **日志与备份分离**：`logs/operator/` 在仓库根（`.gitignore` 忽略），不在
  `sfo backup` 的 `<state>/` 归档范围内；
- 这是**有意的信任选择**：把"人机交互入口"等同于"操作员"。用户已明确：本轮**暂不
  收紧凭据脱敏与 shell 放行规则**，此处如实记录现状，不掩饰。

**影响**：提示词注入或模型误判可以让白名单命令以操作员身份读写本机文件，并把同 uid
可读的敏感内容带入对话/事件；审计只能事后追查，不能事前阻止。

**现状证据**：

- `stackflowos/session/operator.py::OperatorTools._shell_exec` —— 读取
  `OperatorCfg`/`SecurityCfg`，clamp 超时、校验 cwd、调用 `wrap_shell_command` 与
  `run_shell`，记录 `_log_shell`。
- `stackflowos/session/operator.py::OperatorTools._validate_shell_command` /
  `::_validate_del_targets` —— 白名单、控制符、危险模式与 `rm` 目标约束。
- `stackflowos/session/shell.py::run_shell` / `::_kill_group` / `::_Pump` /
  `::shell_env` —— 超时/取消杀进程组、输出封顶、密钥环境变量剔除；本轮补齐了
  `CancelledError` 时杀进程组（停止按钮不再留孤儿 shell）。
- `stackflowos/session/operator.py::OperatorTools._audit` /
  `::OperatorTools._log_shell` —— `operator.action` 与 `logs/operator/` 的脱敏/截断。
- `stackflowos/session/chat.py::_agent_loop` / `::_run_tool` —— 工具步数
  （`operator.max_tool_steps`，默认 12，0=不限但 1h 墙钟兜底）、重复调用容忍
  （`operator.repeat_call_limit`，默认 1）、结果回灌上限、`operator.action` 审计。
- `stackflowos/config.py::OperatorCfg` / `::SecurityCfg` —— 上限与默认值。
- `tests/test_operator.py`、`tests/test_operator_shell.py` —— 白名单/超时/输出/取消。

**缓解**：把 `operator.shell_commands` 缩到最小；不需要时设 `security.allow_shell=false`；
开 `security.sandbox=auto`；用独立 OS 用户/容器运行 hub；不要把敏感凭据放在 hub 同
uid 可读的路径；把 `operator.action` 与 `logs/operator/` 纳入审计/保留流程（但不进
备份）；需要强隔离时把 operator 工具降级为 approval-gated 或加交互确认。

**是否计划内**：否（有意信任选择；用户明确暂不收紧凭据脱敏与 shell 放行规则）。

---

## 7. pi Agent：Posture A（只审计、不进审批）与进程生命周期

**限制**：pi 屏是操作员自己的终端，不是工人 Agent：

- pi 运行 `pi --mode rpc` 子进程，cwd 是项目 workspace；pi 自己的 `bash`/`write` 等
  工具由 pi 直接执行，**不经过 `approval.0`**；SFO 只做持久审计
  （`pi.tool.start`/`pi.tool.end` 等）与事件投影；
- 写路由（`POST /api/pi/command`、`/api/pi/stop`、`/api/pi/ui/respond`）只允许
  operator（403 fail-closed）；读路由（state/thread/models/status）登录可读；
- **首屏会拉起进程**：`GET /api/pi/state` 与其它 `_forward` 命令一样会
  `PiRuntime.acquire()`——进程不存在时先 spawn 并完成握手。这是有意设计：首屏就能
  看到该项目的 pi 进程与 PID，而不是假离线态；代价是"打开 pi 屏"本身会启动一个
  Node 子进程；
- **生命周期**：归档/删除/完成项目时，`App` 通过扩展钩子
  `on_project_closed` 停掉该项目的 pi 进程（删除时在清理 workspace 之前）；空闲
  回收由 `pi.session_ttl_s`（默认 1800s，0=不回收）与 `pi.max_processes`（默认 4，
  超出按 LRU 淘汰）控制；会话文件在 `<state>/pi/<project_id>/`，重启/回收后按
  `active-session.json` 或最新 `.jsonl` 续接；
- **无 SFO 沙箱**：pi 子进程以 hub 的 OS 用户、完整环境（叠加 `pi.env`）运行，SFO
  不对 pi 的工具执行施加 Landlock/bwrap 或审批；pi 的动作只受 pi 自身权限与
  operator-only 门禁约束；
- **硬杀风险**：hub 被 SIGKILL 时不执行 `stop_all()`，独立 session 里的 pi 子进程
  会成为孤儿并继续写同一份 `.jsonl`；新 hub 续接该文件时两者可能并发追加；
- **Phase 3 未做**：pi 工具调用桥接 SFO 审批（Posture B）与 `get_session_stats`
  token/成本回写计费都还没实现。

**影响**：pi 的写/执行动作没有审批闸门，只能靠"只有 operator 能驱动"与事后审计；
提示词注入或误操作可在 workspace/同 uid 范围内造成实际改动；硬杀 hub 后存在孤儿
进程与并发写会话的风险；打开 pi 屏会实际消耗进程/Node 资源。

**现状证据**：

- `stackflowos/pi_agent/api.py::PiExtension.routes`（写路由 operator 门禁）、
  `::PiExtension.on_project_closed`（调用 `runtime.stop`）；`_forward` 调
  `PiRuntime.command` → `acquire`（spawn + `get_state` 握手）。
- `stackflowos/pi_agent/runtime.py::PiRuntime`、`::PiProcess`、
  `::PiProcess.start`（`create_subprocess_exec`，无沙箱包装）、`::acquire`、
  `::stop`、`::stop_all`、`::_session_dir`（`<state>/pi/<project_id>`）、
  `::ACTIVE_SESSION_FILE`（会话续接标记）。
- `stackflowos/pi_agent/bridge.py::translate`（`pi.tool.start/end` 审计事件、
  `pi.delta` 等 ephemeral 事件，`CLIP_CHARS = 4000`）。
- `stackflowos/config.py::PiCfg`（`enabled=False`、`session_ttl_s=1800`、
  `max_processes=4`、`env` 脱敏等）；`stackflowos/extensions.py::notify_project_closed`
  与 `stackflowos/app.py::App.archive_project` / `::App.delete_project` /
  `::App.complete_project` 的调用点。
- `stackflowos/observability/backup.py::_INCLUDE_ENTRIES` 已包含 `pi`。
- `docs/team/pi.md` 记录协议、事件与界面；`tests/test_pi_agent.py` 覆盖主要路径。

**缓解**：只把 pi 接在信任的 operator 账号上；远程访问必须 TLS 且不给 viewer；
`pi.enabled=false` 关闭整块能力；为 pi 单独配置受限环境/工作目录；硬杀 hub 后按
`docs/team/pi.md` 手动 `pkill -f "pi --mode rpc"` 或 `POST /api/pi/stop` 再继续；
定期清理不再用的会话文件。

**是否计划内**：部分。Posture A 当前保留；Phase 3 的审批桥与计费未排期；
"首屏拉起进程"与"归档/删除/完成停进程"是有意行为。

---

## 8. 多话题对话边界：上限、写放大、全局 active、200 条/话题

**限制**：主对话已从单线程升级为多话题（`chat.json` v2），但边界仍明确：

- **数量上限**：`create_thread` 硬上限 `MAX_THREADS = 100`（超限返回 409，归档话题
  也计入总数）；当最后一个可写话题被归档/删除时，系统会自动补建一个空话题，该兜底
  话题不受硬上限约束——反复归档兜底话题会让总数超过 100，直到删除/清理归档话题才
  回落；
- **每话题 200 条**：`MAX_HISTORY = 200`；超过后从最前面裁剪，更早内容只通过滚动摘要
  保留在 prompt 中（**仅当该话题触发了压缩**；未达到 `COMPACT_AT_TOKENS` 就被裁掉的
  最早消息不会自动补进摘要，属于直接丢弃），不再作为完整消息出现在历史/API；
  `GET /api/chat` 的 `limit` 上限也是 200（默认 100），前端刷新时按 `limit=200`
  拉取并按窗口渲染；
- **写放大**：每次消息/状态变化都整文件重写 `chat.json`（紧凑 JSON、无顶层
  `messages`/`summary` 镜像、`meta.tools.args` 截断），但仍是整文件原子替换；话题多、
  消息多时写盘与 fsync 成本随总大小增长；
- **`active_thread_id` 全局唯一**：服务端只有一个当前话题；多标签页共享并通过
  `chat.threads` 同步，A 标签页切换话题也会影响 B 标签页的当前话题；
- **可见流单路**：同一话题同时只跑一轮（409），不同话题可并行回复；但前端只把
  `thread_id` 匹配当前话题的 delta 折进气泡，后台话题的回复要到历史/切回时才可见；
- **消息长度**：`send_user` 会先把超过 8000 字的用户输入截到 8000；prompt 中
  `PER_MESSAGE_CHARS = 4000` 的截断只影响历史窗口，当前用户消息会以完整原文占据
  唯一槽位（本轮修复了 >4000 字时重复注入两次的问题）；
- **损坏隔离**：截断/坏 JSON 的 `chat.json` 会被重命名为 `chat.json.corrupt-<ts>`
  并以新默认话题启动；坏 thread 行/重复 id 跳过并告警；旧 v1（顶层
  `messages`/`summary`）与带镜像的旧 v2 可迁移，但新写入不再保留顶层镜像；
- **前端启动顺序**：先等 `/api/state` 快照再连 SSE，避免 `since=0` 内存尾窗口里
  后台话题的 `chat.delta` 被当成当前话题；快照失败时仍会连 SSE 作为兜底，但快照
  前丢弃 `chat.*` 事件。

**影响**：话题不是无限归档库；超长对话的早期细节只能靠已生成的摘要回忆（未压缩部分
可能已裁掉）；`chat.json` 过大时
每次发送都变慢；多标签页对"当前话题"的切换互相影响；后台并行回复不会实时显示；
超过 8000 字的输入被截断；损坏文件虽不阻断启动，但被隔离的历史不会自动恢复。

**现状证据**：

- `stackflowos/session/chat.py::MAX_THREADS`、`::MAX_HISTORY`、
  `::AUTO_TITLE_CHARS`、`::ChatService._save`（v2 + `compact=True`）、
  `::ChatService.create_thread`（上限 409）、`::ChatService._pick_active_thread` /
  `::_choose_active_after`（只选非归档；否则补建空话题）、
  `::ChatService._quarantine_state` / `::_thread_from_state`（坏文件/坏行容错）、
  `::ChatService.send_user`（8000 字截断、同话题 409）、`::ChatService._llm_reply`
  （>4000 字单条注入）。
- `stackflowos/session/chat_context.py` 模块文档（`MAX_HISTORY` 的裁剪/摘要语义）、
  `::PER_MESSAGE_CHARS`、`::tail_messages`、`::prompt_messages`。
- `stackflowos/util/jsonio.py::write_json`（`compact=True` 分支）。
- `stackflowos/web/api.py::WebAPI.chat_history`（`limit` 上限 200）、
  `::WebAPI.chat_send` / `::chat_cancel` / 话题 CRUD 路由。
- `webui/src/state/store.ts::bootStore`（先 snapshot 再 SSE）、`::applySnapshot`、
  `::applyChatHistory`、`::applyEvent`（未加载时丢弃 chat.*、`thread_id` 过滤）；
  `webui/src/screens/chat/index.tsx`（`getChat(200, ...)`）。
- `tests/test_chat_threads.py`、`tests/test_chat_compaction.py`、
  `tests/test_chat_context.py`、`tests/test_front_chat_threads.py`。

**缓解**：定期归档/删除不再需要的话题；超大 `chat.json` 可在停 hub 后归档旧话题；
把事件流当作权威审计（对话只是操作员交互记录）；多标签页避免同时切换当前话题；
长输入拆成多轮或写入文件再让助手读取。

**是否计划内**：否（当前取舍）。`MAX_THREADS`/`MAX_HISTORY` 是常量，不是配置项；
持久化仍走 JSON 整文件替换。

---

## 9. attached-rw / workspace_git / 接入目录骨架

**限制**：

- **不隐式写骨架**：`project.attach` 只登记外部目录；即使 `allow_writes=true`
  （attached-rw），接入时也以 `write_files=False` 调 `_onboard_project`，不会向已有
  目录写 `brief.md`/`tasks/` 等骨架；`attached-ro` 更不会写；
- **缺骨架只 warn**：健康检查对 `external`/`attached-*` 缺骨架标 `warn`（managed
  项目仍标 `fail`），`fix` 提示"接入已有目录不强制骨架，勿污染仓库"，不再建议对
  已有目录运行 `sfo project scaffold`；只有操作员显式执行 `sfo project scaffold` /
  `POST /api/projects/{id}/onboard` 才会写（`attached-ro` 会拒绝）；`sfo project scaffold`
  对 external 项目实际写入骨架时会在 stderr 打印警告，提醒先确认不污染已有仓库；
- **外部目录永不删除**：归档/删除只删登记记录与系统工作区；删除 attached 项目时
  `external_workspace_preserved=true`，即使传 `purge_workspace=true`；
- **attached-ro 写入/执行在 worker 侧直接拒绝**：`fs.write`/`fs.delete`/`shell.exec`
  在 `ToolExecutor` 的只读检查处就拒绝，不会进入审批；`attached-rw` 仍走正常审批；
- **workspace_git 是显式 opt-in**：`security.workspace_git` 默认 `false`，只对
  attached-rw 且带 `task_id` 的任务生效；开启后每个任务用 `task/<project>-<task>`
  分支并在任务结束时尝试提交（`workspace_git_commit=true`）；如果工作区不是 git
  仓库，`ensure_repo()` 会执行 `git init` 并创建初始空提交；如果工作区是更大仓库
  的子目录，则拒绝（避免 reset 外层仓库）；不 push、不配 remote、不删分支；回滚
  `POST /api/projects/{id}/git/rollback` 只允许 operator 且在 attached-rw 上；脏工作区
  默认拒绝（409），`force=true` 才先把未提交改动存到 `refs/sfo-rollback-stash/*`；
- 所有 git 调用都带超时、禁用 hooks（`core.hooksPath=/dev/null`）与签名；但多个
  任务/多个 Agent 在同一外部 worktree 上仍可能互相覆盖，git 隔离不是并发写锁。

**影响**：接入目录的项目开箱时可能持续显示 `warn`（缺骨架但不阻塞）；开启
`workspace_git` 会在外部目录里初始化/提交 git 历史，属于对用户目录的写操作；回滚
只覆盖 git 跟踪的内容；attached-rw 的写仍依赖审批/规则；删除项目后外部目录按设计
保留。

**现状证据**：

- `stackflowos/app.py::App.attach_project`（`_onboard_project(..., write_files=False)`）、
  `::App.archive_project` / `::App.delete_project` / `::App.complete_project`、
  `::App._purge_workspace`（外部目录拒绝 purge）。
- `stackflowos/projects/health.py::build_report` —— `attached` 缺骨架 `_WARN` 与
  "勿污染仓库" 的 `fix`；`::_check`。
- `stackflowos/cli.py::_project_scaffold_cmd` —— external 项目写骨架时输出 `[warn]`
  提示。
- `stackflowos/units/worker.py` / `stackflowos/agents/tools.py::ToolExecutor._prepare`
  与 `READ_ONLY_BLOCKED_TOOLS`；`stackflowos/permission_view.py::READ_ONLY_BLOCKED_TOOLS`。
- `stackflowos/agents/runner.py::AgentRunner._git_begin` / `::_git_end`（仅
  attached-rw）、`stackflowos/agents/workspace_git.py::WorkspaceGit`（`ensure_repo`、
  `task_branch`、`commit_task`、`rollback`、`DIRTY_WORKSPACE_CODE`）、
  `stackflowos/agents/git_api.py::ProjectGitAPI.project_git` / `::project_git_rollback`。
- `stackflowos/projects/onboarding.py::ensure_scaffold` / `::writable_mode`；
  `tests/test_attached_workspace_policy.py`、`tests/test_agent_workspace_git.py`、
  `tests/test_projects_health.py`、`tests/test_project_onboarding_app.py`。

**缓解**：接入目录前先备份；需要骨架时由操作员显式执行 scaffold 并自行审阅 diff；
`workspace_git` 只在确实是 git 仓库的 attached-rw 项目上开启，并先确认初始 commit
符合预期；回滚前提交或确认 `force` 的 stash 行为；不要把 attached-rw 当多写者共享
目录。

**是否计划内**：否（有意的目录保护）；`workspace_git` 的并发冲突不在本轮范围内。

---

## 10. 权限视图是启发式展示，不是策略求解器

**限制**：`GET /api/permissions` 与 UI 的权限卡/权限区块是**只读投影**：

- 默认结果由配置与能力风险静态推导（`_default_outcome`），不是对每个真实请求
  调用 `PolicyEngine`；
- 规则"是否相关"按项目 id、路径前缀重叠、能力归属、principal `fnmatch` 做启发式
  判断（`_project_relevant` / `_capability_relevant` / `_agent_relevant`）；路径
  glob 只做固定前缀重叠近似；
- 能力矩阵里的 `allow_rules`/`deny_rules` 是规则条数（通配 `capability="*"` 会同时
  计入每个能力行，按设计不重复计数），不代表"当前动作必然被放行/拒绝"；优先级、
  过期、uses_left、风险上限等仍以 `PolicyEngine` 实时判定为准；
- 规则 `scope` 在视图里按与审批预览相同的脱敏器处理（`_redact`），匹配判断仍用
  原始规则；所以视图里的 scope 可能与真实匹配串不同；
- 待审批列表每项目/每 Agent 有上限（`PENDING_LIMIT = 100`），不是全量；
- 项目视图的 Agent 列表跳过 `dead` 行；历史 `blocked` 等仍会显示状态，但不代表当前
  权限判定。

**影响**：权限视图适合回答"谁大概能做什么、哪些规则覆盖了什么、谁在被什么卡住"，
不适合作为安全审计/合规判定的唯一证据；若据此推断"某动作一定自动放行"可能被
`PolicyEngine` 的实际判定推翻。最终证据应看 `approval.auto`/`approval.requested`/
`approval.decided` 事件与 `/api/rules`。

**现状证据**：

- `stackflowos/permission_view.py::SCHEMA`、`::build_permission_view`、
  `::_capability_matrix`（通配计数）、`::_project_relevant`、
  `::_capability_relevant`、`::_agent_relevant`、`::_annotate_rule`（scope 脱敏）、
  `::READ_ONLY_BLOCKED_TOOLS`、`::PENDING_LIMIT`。
- `stackflowos/security/policy.py::PolicyEngine`（权威判定）；`stackflowos/web/api.py::WebAPI.permissions_view`
  （登录可读、viewer 可读、GET-only）。
- `tests/test_web_permissions.py`、`tests/test_front_permissions.py`；
  `docs/team/repair-permissions.md`（视图契约）。

**缓解**：把权限视图作为导航与解释工具；需要精确结论时查看对应事件或直接看策略规则；
发现视图与实际不符时按 bug 处理并补回归测试。

**是否计划内**：否（只读投影的刻意设计）。

---

## 11. 自治与历史 roster：失败聚合、保留期与默认关闭

**限制**：

- **默认全关**：`autonomy.enabled=false`、`dispatch_mode=off`、`approve_mode=off`；
  三个开关独立，只有人显式开启并划定围栏后才会有自动派工/代理审批；
- **失败聚合读取历史 roster**：巡检 `_check_agent_failure` 会在 `failure_window_s`
  （默认 3600s）窗口内聚合 supervisor 花名册里所有 `blocked`/`failed` Agent（按
  role + error_code），**不区分其任务是否已关闭**；历史终态行在保留期内仍可能贡献
  finding；`events.failure_burst` 统计窗口内的 `failure.detected` / `unit.failed` /
  `agent.failed` / `tool.error` 事件（`unit.failed` 仅作历史兼容名）；
- **历史保留期**：`agents.roster_retention_days`（默认 7 天，`0` 禁用）在启动与聚合
  循环里清理 `last_seen` 早于阈值的终态 Agent；非终态与近期行保留；每个项目保留最近
  5 条已结束 aggregator 记录。超过保留期后历史 blocked/failed 不再被聚合，但事件流
  仍保留完整历史（因此"事件里有、roster 里已清"是正常现象）；
- **健康检查口径**：`agents.active` 只把"仍阻塞开放任务"的 blocked Agent 视为告警
  （带 `task_id` 且该任务已不在 todo/doing/review 的历史 blocked 被忽略；无
  `task_id` 的 blocked 仍会提示）；
- **自动审批围栏**：guardian 只处理单条 pending 请求（`mode=once`），受能力白名单、
  `HARD_DENY_CAPABILITIES`（删除/系统/项目管理/杀进程/审批等永久人工）、风险上限、
  项目/角色、workspace 路径、shell 正则/域名白名单、人类否决冷却、小时配额约束；
  `shell.exec` 默认不自动批准；没有多级审批/改派；
- **巡检噪声**：`autonomy.patrol.started/completed` 每个周期都会写事件；前端事件页
  默认隐藏巡检心跳（可显式打开），现场面板始终过滤这类 heartbeat 与 `lease.renewed`；
  事件日志/回放仍保留它们。

**影响**：打开自治前需先 `observe` 观察；历史失败突发可能触发一次 finding/派工，
直到 retention 清理或窗口滑出；默认关闭时不会自动做任何事；自动审批只覆盖人预先
划定的低中风险、单次请求，不会升级或改派。

**现状证据**：

- `stackflowos/config.py::AutonomyCfg`（默认值）与 `::AgentsCfg.roster_retention_days`；
  `stackflowos/autonomy/models.py::HARD_DENY_CAPABILITIES`、`::DISPATCH_MODES`、
  `::APPROVE_MODES`。
- `stackflowos/autonomy/patrol.py::collect_snapshot` / `::run_checks` /
  `::_check_agent_failure`；`stackflowos/autonomy/guardian.py`；
  `stackflowos/autonomy/service.py::AutonomyService`（状态文件
  `<state>/state/autonomy.json`、`report_keep` 默认 20、历史记录）。
- `stackflowos/agents/supervisor.py::AgentSupervisor.prune_finished`（`keep_days`）、
  `stackflowos/app.py::App._roster_retention_days` / `::_cleanup_tmp_dir` /
  `::App._aggregation_loop`（周期清理）。
- `stackflowos/projects/health.py::build_report`（`agents.active` 仅开放任务的
  blocked）；`webui/src/screens/chat/WorkPanel.tsx::EPHEMERAL_EVENTS` 与
  `webui/src/screens/events/index.tsx`（隐藏巡检心跳开关）。
- `tests/test_autonomy_*.py`、`tests/test_projects_health.py`、
  `tests/test_aggregation.py`、`docs/autonomy.md`。

**缓解**：先开 `observe` 跑几轮；把 `approve_capabilities` 限定到最小集合；给自治
配比人类更低的配额；用事件页过滤/搜索检查历史；保留期设为符合运维节奏的值（0 表示
永不清理 roster，只适合短生命周期实例）。

**是否计划内**：否（默认关闭 + 围栏是有意设计）。

---

## 12. 备份不是一致性快照；覆盖范围与 restore 语义

**限制**：`sfo backup` 在 hub 运行中**逐文件**遍历打包，没有全局停写/快照点，不同
文件可能来自不同瞬间；归档覆盖范围（`observability/backup.py::_INCLUDE_ENTRIES`）：

- `config.json`（默认把 secret-looking 字段脱敏为 `***`，`include_secrets=True` 才
  原样）、`state/`（规则/审批/记忆/chat/agent-chat/autonomy 等）、`projects/`（含
  workspace）、`events/`、`agent-context.db`（存在时连同 `-wal`/`-shm`）与 `pi/`；
- 明确**排除** `run/`、`tmp/`、`logs/`、`backups/`；仓库根 `logs/operator/`、
  以及仓库根遗留的 `.artifacts/` 不在归档内（托管项目工作区内的 `.artifacts/`
  随 `projects/` 一起打包）；
- `tmp/` 由启动时的 `cleanup_scratch` 按 `storage.tmp_keep_days`（默认 7 天，0=禁用）
  清理；`agent-context.db` 与 `pi/` 会计入备份体积；
- `agent-context.db(-wal/-shm)` 是按文件拷贝而非 SQLite `.backup` API；运行中复制
  可能需要 SQLite 通过 WAL 恢复，严格一致应停 hub；
- `restore` 会**替换整个 state 目录**：`force=True` 时先自动备份当前 state，再把
  归档换入；被排除的 `run/tmp/logs/backups` 不会从旧 state 带入（归档若位于 state
  内则通过 hardlink 保留到新 `backups/`）；`***` 占位会用目标机当前配置回填，缺失
  的 secret 保持 `***` 并在结果里统计 `restored`/`missing`；
- 默认 `observability.backup_keep=7`，`sfo backup --keep N` 可覆盖；`deploy/` 附带
  每日 `stackflowos-backup.timer`（`Persistent=true`）调用
  `python3 -m stackflowos backup`，但定时器本身不保证停写一致性；
- 恢复的 manifest/sha256 校验保证归档自洽，不保证来源可信；恶意但自洽的归档仍会被
  恢复，只应从自己产生的备份恢复。

**影响**：运行中备份可能得到"事件 seq 与 projects 状态/agent-context.db/pi 会话不在
同一瞬间"的组合；需要严格一致时只能停 hub 或接受跨瞬间窗口；脱敏备份恢复到全新
机器时缺失的 secret 需要手工补；归档整体仍含业务数据/审批记录/pi 会话与 agent 上下文，
属敏感文件；修复前的旧备份不包含 `agent-context.db`/`pi/`。

**现状证据**：

- `stackflowos/observability/backup.py::create_backup`（`include_secrets=False`
  默认、逐文件打包）、`::_INCLUDE_ENTRIES`、`::_EXCLUDED`、
  `::_iter_backup_files`（skips symlink/special）、`::cleanup_scratch`。
- `stackflowos/observability/backup.py::_redacted_config_payload` /
  `::_redact_secret_tree` / `::_restore_masked_secrets`、`::restore`（校验、staging、
  自动备份、整树替换、保留 state 内归档）、`::backup_status`、`::list_backups`。
- `stackflowos/config.py::ObservabilityCfg.backup_keep`、`::StorageCfg.tmp_keep_days`；
  `stackflowos/app.py::App._cleanup_tmp_dir`（启动时清理）。
- `stackflowos/cli.py` 的 `backup`（`--include-secrets`/`--keep`/`--dest`）、
  `restore`、`backup-status`；`deploy/stackflowos-backup.service` /
  `deploy/stackflowos-backup.timer`；`docs/team/ops.md` §4。
- `tests/test_ops_backup.py`（默认脱敏、显式明文、`agent-context.db`/`pi` 覆盖、
  tmp 清理、restore 安全）。

**缓解**：严格一致场景先停 hub（或维护窗口）再备份；定期做 restore 演练；备份文件
保持 0600/异地加密；需要明文 secret 时用 `sfo backup --include-secrets` 并单独保管；
恢复后检查 `missing` secret 并补齐；把 `backup.timer` 的失败接告警。

**是否计划内**：否。运行中一致性快照需要存储层配合，当前取舍是"停 hub 或接受跨
瞬间"；脱敏已作为默认行为。

---

## 13. chat/agent chat/pi 的 delta 是临时事件，不可回放

**限制**：`chat.delta`、`agent.chat.delta`、`pi.delta`、`pi.thinking.delta`、
`pi.tool.delta`、任意 `*.delta`、`stream.chunk` 是 transient 事件：分配 `seq` 并
实时广播，但**不写盘**；持久化回放（`since`/`query`）会跳过它们，`health()` 用
`replay_skipped_transient` 计数。内存 deque 仍保留最近记录，因此 `tail()` 与
`GET /api/events/stream?since=0` 的尾窗口可能包含最近的 ephemeral 记录（这也是前端
必须先拿快照再连 SSE 的原因之一）。

**影响**：SSE 断线期间丢失的增量无法从事件历史补回；重连后只能等最终消息/快照；
不能从事件日志重建"半截流式文本"；前端在重连/切换话题时丢弃 pending delta，由最终
`chat.message`/`agent.chat.message` 或 `pi.settled` 后的 `get_messages` 覆盖；需要
完整流式历史时只能由调用方/网关自行记录。

**现状证据**：

- `stackflowos/l2/eventlog.py::EventLog.EPHEMERAL_TYPES`、`::EventLog.is_transient`
  （匹配 `*.delta` 后缀）、`::EventLog.append_record`（ephemeral 不落盘但仍进内存）、
  `::EventLog._skip_replay_transient`、`::EventLog.health`。
- `stackflowos/pi_agent/bridge.py::translate`（`pi.delta` / `pi.thinking.delta` /
  `pi.tool.delta`）；`stackflowos/pi_agent/api.py`（`get_messages` 对账）。
- `stackflowos/web/server.py::WebServer._serve_sse`（`since=0` 用 `tail(limit)`）。
- `webui/src/state/store.ts::bootStore` / `::applyEvent`（丢弃 pending delta、按
  快照/最终消息重建）；`webui/src/screens/pi/usePiSession.ts`（`pi.settled` 后
  `get_messages`）。
- `stackflowos/storage/consistency.py` 同样忽略 transient 行。

**缓解**：以最终 `chat.message` / `agent.chat.message` / `pi.settled` 后的
`get_messages` 为准；UI 重连后刷新状态；需要完整流式历史时由调用方/网关自行记录
（当前代码没有该能力）。

**是否计划内**：否（设计取舍：避免把半截消息写进审计/回放）。

---

## 14. 无 OTel 导出、指标重启归零；通知尽力而为

**限制**：

- 没有 OpenTelemetry exporter（无 otel 依赖、无 OTLP 上报），只有 Prometheus 文本
  `GET /api/metrics`；
- 指标是进程内计数器（HTTP/SSE/队列等用 `WeakKeyDictionary`/内存结构），hub 重启
  归零；`sfo_events_total`/`event_seq` 这类基于持久 seq 的指标除外；
- 指标口径：`sfo_http_requests_total` 只统计经过 API 路由的 `/api/*`，`/healthz`、
  静态资源和 SSE 建连不计（在线 SSE 看 `sfo_sse_clients`）；队列深度无来源时输出
  `-1`，另有 `sfo_agent_queue_known` 0/1；`sfo_approvals_decided_total` 启动回填
  只查最近 1000 条；
- webhook 通知尽力而为：默认重试 1 次（可配，代码上限 3 次）、有界待发/在途队列
  （`_MAX_INFLIGHT=32`、`_MAX_PENDING_TASKS=256`）、每 sink 限流；失败只记
  `approval.notified` 事件，不落盘重投、hub 停时无补发；发送前已对 payload 脱敏。
- 失败事件以 `failure.detected` / `failure.action` / `agent.failed` 为主；
  `notify_events` 默认订阅前两者中的 `failure.detected` 与 `agent.failed`。
  `unit.failed` 仍被自治的失败事件集合接受，但当前核心代码没有发射点。

**影响**：无法直接接入 OTel 后端/分布式追踪；重启后计数断档，跨重启趋势要用事件
日志或外部存储；通知可能丢/重复（接收方需要按事件 seq 去重）；hub 停机窗口的通知
不会补发。

**现状证据**：

- `stackflowos/observability/metrics.py` 模块文档与 `::MetricsExtension`、
  `::_queue_depth`、`::build`（`/api/metrics`）；`sfo_agent_queue_depth`/
  `sfo_agent_queue_known` 口径见该文件。
- `stackflowos/observability/notifications.py` 模块文档、`::_MAX_INFLIGHT` /
  `::_MAX_PENDING_TASKS`、`::Sink.retries`（默认 1，`min(3, ...)`）；
  `::NotificationExtension` 的失败落 `approval.notified`。
- `stackflowos/config.py::ObservabilityCfg`（`notify_events` 默认含
  `approval.requested` / `approval.expired` / `approval.timeout` /
  `failure.detected` / `agent.failed` / `sys.booted` / `sys.shutdown`）。
- `pyproject.toml::[project].dependencies` 只有 `pynng`，没有 OTel SDK。
- `docs/team/ops.md` §9.2（进程内计数器、重启归零）、§9.6（通知尽力而为）；
  `docs/operations.md` 监控条目已补口径说明。

**缓解**：用 Prometheus 抓取 + 告警规则；关键审计读 eventlog，不依赖指标；通知
接收方按 seq 幂等；需要 OTel 时在 hub 外做桥接/自建 exporter（当前代码没有）。

**是否计划内**：部分。README 长期项列了"OpenTelemetry 导出"（无排期）；
指标进程内/重启归零与通知尽力而为是当前取舍，不计划改成持久计数/可靠队列。

---

## 15. 测试覆盖缺口：沙箱/组播/pyzmq/真实 LLM/IPv6/openssl/git 等；仅 Linux 沙箱

**限制**：

- **测试规模与运行方式**：当前 pytest 全量约 **1700 用例**（unittest 风格，pytest
  运行）；仓库自带 `.venv` 已装 pytest 9.2 + pynng + pytest-subtests。统一入口
  `scripts/test-report.sh` 的解释器顺序是 `$SFO_PYTHON` → `.venv/bin/python` →
  `/tmp/sfo-venv/bin/python` → `python3`，并输出 passed/failed/skipped 与 skip 原因。
- **沙箱**：`tests/test_sec_sandbox.py` / `tests/test_agent_sandbox.py` 在 Landlock
  不可用（或非 Linux）时 skip；本机是否真跑取决于内核。沙箱只有 Linux 后端。
- **真实组播**：`tests/test_dist_discovery.py` 的真实 mDNS 冒烟要
  `SFO_TEST_MDNS=1` 才跑；默认只覆盖编解码/状态机。
- **pyzmq**：`tests/test_dist_zmq.py` 在未安装 pyzmq 时 skip；桥接的真实 socket
  组合未在本机验证（`docs/team/dist.md` §9.9 也记录）。
- **真实 LLM**：`tests/test_llm.py` 用本地 stub HTTP server，`tests/test_llm_api.py`
  用 `mock` provider；仓库内没有对真实网关的联网测试，真实兼容性靠手工 smoke。
- **IPv6 / TLS / git / POSIX shell**：`tests/test_sec_net.py::IPv6PinnedFetchTests`
  在无 IPv6 或绑定 `::1` 失败时 skip；`tests/test_sec_net.py` / `tests/test_sec_tls.py`
  在缺 `openssl` CLI 时 skip；`tests/test_agent_extension.py` /
  `tests/test_agent_workspace_git.py` 在缺 git 时 skip；`tests/test_shell_exec.py`
  的部分用例要求 Linux/POSIX 进程组；`tests/conftest.py` 在 IPC socket 路径超过
  `MAX_IPC_PATH_BYTES`（100）时以明确原因 skip。
- **测试基础设施本身**：`tests/test_test_infra.py` 会检查 pytest-subtests 是否安装、
  支持 AF_UNIX 等，缺失时 skip 而不是失败。
- **前端**：`webui/package.json` 的 `npm test` 运行 `node --experimental-strip-types
  --test`（`pi-event-window.test.mjs` 与新增的 store 行为测试）；其余前端契约仍主要
  由 `tests/test_front_*.py` 的源码/构建断言覆盖，不能完全替代浏览器端到端测试。

**影响**：上述路径的 bug 不会在默认测试里暴露；发布前需要目标环境手工验证，否则
"测试全绿"不等于这些路径可用；skipped 数会随宿主机能力变化，跨机器对比测试结果时
应比较 skip 原因而不是只看总数。

**现状证据**：

- `tests/test_sec_sandbox.py`、`tests/test_agent_sandbox.py`、
  `tests/test_dist_discovery.py`、`tests/test_dist_zmq.py`、`tests/test_llm.py`、
  `tests/test_llm_api.py`、`tests/test_sec_net.py`、`tests/test_sec_tls.py`、
  `tests/test_agent_extension.py`、`tests/test_agent_workspace_git.py`、
  `tests/test_shell_exec.py`、`tests/test_test_infra.py`、`tests/conftest.py`。
- `stackflowos/security/sandbox.py::detect_landlock`（非 Linux 直接不可用）、
  `::audit_startup`（降级写 `sandbox.unsandboxed`，让"没生效"可见）。
- `scripts/test-report.sh`（JUnit 汇总、skip 按 reason 分组、解释器顺序）、
  `scripts/README.md`、`pyproject.toml::[tool.pytest.ini_options]`（`addopts="-rs"`，
  `testpaths=["tests"]`）、`webui/package.json`（`test` 脚本）。

**缓解**：发布前用 `scripts/test-report.sh` 看 skip 原因；在目标环境手工 smoke：
真实网关、真实组播（`SFO_TEST_MDNS=1`）、装 pyzmq 后的桥接、IPv6 环境、git 仓库、
真实浏览器；CI 若存在，应保留 skip 报告而不是把 skip 当通过。

**是否计划内**：部分。测试基础设施（`.venv`、conftest、report 脚本）已补；真实
环境/真实 provider 验证按发布流程做，不计划全部塞进默认测试；仅 Linux 沙箱保留。

---

## 16. 前端：i18n 主路径、单可见流、依赖图固定布局、移动端未真机测试

**限制**：

- **i18n**：基础 `webui/src/i18n/dict.json`（zh/en 各 632 键）+ `extra.ts`（壳文案）
  + 9 个屏各自的 `keys/<screen>.ts`（agents / approvals / autonomy / chat / events /
  pi / projects / settings / units），合计 1700+ 键；`zh` 是源，缺失的 `en` 回退 zh。
  `webui/src/api/client.ts` 的网络/401/HTTP 错误文案仍是中文；后端事件/动态文本不
  翻译。门禁 `tests/test_front_i18n.py` 只保证键存在、`t('...')` 字面键可解析，
  不保证所有 UI 文案都走字典。
- **单可见流**：核心 store 只把匹配当前话题的 `chat.*` 事件折进可见气泡；后台话题
  并行回复要等历史/切换后才能看到；Agent 对话每 Agent 一个 `draft`，同一 Agent
  并发一轮返回 409；pi 流断线后靠 `pi.settled` + `get_messages` 对账。
- **依赖图固定布局**：`webui/src/screens/units/DependencyGraph.tsx`（以及项目详情
  的任务依赖视图）明确"不是 layout engine"——固定宽高/列位，不做力导向/自动缩放；
  大图可读性靠下方列表/详情兜底。
- **移动端**：窄屏只在桌面 Chrome 的 420×900 视口截图检查
  （`docs/team/front.md` §4、`webui/scripts/shot.mjs`），没有真机/iOS Safari/
  Android 测试；响应式主要靠 Astryx 组件和少量 `useMediaQuery`。
- **事件/审批降噪**：事件页默认隐藏 `autonomy.patrol.*` 巡检心跳（有开关）；现场
  面板固定过滤心跳与 `lease.renewed`；审批超时以横幅 + toast 呈现（最近队列上限
  20，来自 `/api/approvals.timeouts` 与 SSE），不提供改派/升级流程。
- **测试覆盖**：`webui/tests/` 目前只有少量 `node:test` 行为测试（pi 事件窗、store
  reducer 等）；多数屏幕仍靠 Python 侧源码/构建产物断言，浏览器端到端未纳入默认
  `npm test`。

**影响**：英文界面仍会看到中文错误/动态文本；后台话题回复不是实时可见；大依赖图
可读性有限；触屏和移动浏览器行为未经验证；巡检事件默认不可见（需要时可开开关）；
审批超时提示不改变 fail-closed 与人工处理流程。

**现状证据**：

- `webui/src/i18n/index.ts`（zh 为源、en 缺失回退 zh）、`webui/src/i18n/dict.json`、
  `webui/src/i18n/extra.ts`、`webui/src/i18n/keys/`（9 个屏字典）；
  `webui/src/api/client.ts`（中文错误文案）；`tests/test_front_i18n.py`。
- `webui/src/state/store.ts::applyEvent`（`forActive`、`chat.threads`、审批超时
  toast）、`::bootStore`；`webui/src/screens/events/index.tsx`（隐藏巡检心跳开关）；
  `webui/src/screens/approvals/index.tsx`（超时横幅）；`webui/src/screens/chat/WorkPanel.tsx::EPHEMERAL_EVENTS`。
- `webui/src/screens/units/DependencyGraph.tsx`；`webui/scripts/shot.mjs`；
  `docs/team/front.md` §4；`webui/package.json`（`test` 脚本）。
- `tests/test_front_chat_threads.py`、`tests/test_front_permissions.py`、
  `tests/test_front_pi_session.py`、`tests/test_front_pi_stream.py` 等。

**缓解**：中文作为主控台语言、英文覆盖主路径；大依赖图用列表/详情兜底；移动端用
桌面窄视口验收，真机问题按 bug 处理；并发流保持"一次一轮"的产品约束；事件页需要
看巡检心跳时打开开关。

**是否计划内**：否（当前前端取舍）。i18n 全量、并行流渲染、自动图布局、真机矩阵与
完整浏览器 E2E 都属于未排期改进。

---

## 附：如何复核与更新本文

```bash
# 例：确认本条证据仍在（符号搜索比行号稳定）
grep -n "def _acquire_hub_lock" stackflowos/app.py
grep -n "EPHEMERAL_TYPES\|def is_transient" stackflowos/l2/eventlog.py
grep -n "def create_backup\|_INCLUDE_ENTRIES\|def cleanup_scratch" stackflowos/observability/backup.py
grep -n "MAX_THREADS\|MAX_HISTORY\|def _quarantine_state" stackflowos/session/chat.py
grep -n "def on_project_closed" stackflowos/pi_agent/api.py stackflowos/extensions.py
grep -n "def _shell_exec\|def _validate_shell_command" stackflowos/session/operator.py

# 存储分叉只读检查
python3 -m stackflowos.storage.consistency --state-dir .stackflowos

# 后端全量（.venv 已装 pytest + pynng + pytest-subtests；skip 原因会汇总）
./scripts/test-report.sh

# 前端行为测试
cd webui && npm test
```

更新规则：

1. 修改本文引用的代码时，在同一个改动里更新对应条目；删掉代码就删掉条目，不要
   留下"曾经没有"的断言。
2. 新限制必须能指出代码位置（`路径::符号`）和影响；没有代码证据的猜测不要写进来。
3. 如果某条已修复（例如排队 drain、rollback 保护、备份脱敏、审批超时可见性、
   worker 回收、attached-rw 骨架告警），从限制清单移除、改写或降级为边界说明，
   不要继续写成"没有"。

相关文档：[README.md](../README.md)、[self-hosting.md](self-hosting.md)、
[operations.md](operations.md)、[architecture.md](architecture.md)、
[team/dist.md](team/dist.md)、[team/sec.md](team/sec.md)、[team/ops.md](team/ops.md)、
[team/front.md](team/front.md)、[team/pi.md](team/pi.md)。
