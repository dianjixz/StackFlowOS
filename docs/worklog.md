# 工作记录

按项目 AGENTS.md：至少每小时记录一次；阶段完成即提交。

## 2026-11-24

### 09:20–09:35 基线、团队契约与扩展点
- 基线：`691 passed / 592 subtests`，先提交前一轮未提交的 per-agent chat 功能（`457eb98`）。
- 通读 `docs/units-plan.md`、`security-fix-plan.md`、`config.py`、`app.py`、`web/api.py`、`web/server.py`。
- 建立团队模式：`docs/team-plan.md` 定义 7 个工作流（sec / llm / agent / units / ops / dist / front）、文件所有权、API 契约、验收标准；team task `task-1`…`task-7` 已建，7 个 teammate 已并行启动。
- Lead 完成扩展点：`stackflowos/extensions.py`（隔离式 build/start/stop/units/routes/capabilities/health/on_config）、App 生命周期与单元合并、`WebReply` + `current_auth`、扩展路由注册。
- 扩展配置 schema：`llm.routes/fallback/rpm/tpm/预算/stream`、`agents.task_timeout_s/max_tool_calls/queue_max/config_reload_s`、`skills/plugins/mcp/observability/storage/cluster` 新 section、`web.tls_*/session/users`、`security.sandbox/workspace_git/audit_*`。
- 配置密钥脱敏：`/api/config` 屏蔽 api_key/token/密码；PATCH `***` 回填真实值；`sys.config.updated` 事件不再泄漏密钥。
- 新增 `tests/test_extensions.py`（9 用例）：扩展契约、失败隔离、App 合并/生命周期、扩展路由/WebReply、认证上下文、配置脱敏 round-trip。
- 提交：`feat(core): extension points, expanded config schema, redacted config patches`。
- 并行进度：7 个 teammate 已 claim `task-1`…`task-7`，分别负责安全、LLM、Agent、单元/能力、可观测性、分布式/存储、前端。

### 09:35–09:50 并行工作流交付与首批集成
- sec 完成：TLS 监听、单次 launch token + control socket、会话表/多用户角色、Landlock/bwrap 沙箱、审计脱敏、net.fetch 固定 IP（227 相关测试通过）。
- ops 完成：Prometheus 指标、webhook 通知、备份/恢复/导出、日志轮转。
- dist 完成：事件 gzip 轮转/跨归档、租约 fencing/时钟偏移、SQLite backend + 迁移、mDNS、ZMQ bridge、Dockerfile/systemd。
- agent 完成：优先级队列、任务超时/工具次数、热更新、git 分支隔离、reviewer fs.write、沙箱接线。
- llm 完成：原生 tool calling（OpenAI/Anthropic/Gemini）、流式、usage/cost/上下文/限流/熔断、角色路由/降级。
- units 完成：能力目录、skills/plugins/MCP、单元探针/迟滞/动作/依赖图、UnitClient/unit://；示例插件。
- front 完成：单元三层/详情/依赖图/动作、i18n（518 键）、会话 UI、LLM 用量、能力管理、git/依赖图、流式渲染。
- Lead 接线：`EXTENSION_MODULES` 全部 13 个扩展加载；EventLog 轮转参数、SQLite backend、租约 fencing/作用域；App 生命周期/健康检查/冷备锁；CLI `--tls-cert/--tls-key/--standby`、`sfo url`、`backup/restore/export-events/backup-status/storage-migrate`；`/api/units` summary；skill 注入（worker + agent chat）；`capability.call` approval_id；net.fetch pinned 路径；supervisor.close。
- 提交：`35f9039`（安全）、`f7fc029`（可观测性）、`10d3df5`（分布式）、`38cff17`（Agent）、`659d3dd`（LLM）、`1463893`（单元/能力）、`0d63a5e`/`5200d2b`（Lead 集成）、`56eef95`（前端）。
- 新增测试：`tests/test_feature_endpoints.py`（真实 App + WebServer 跑扩展端点/control socket 单次登录）、`tests/test_extensions.py`（契约/冷备/配置脱敏）、各子系统 `test_sec_*/test_ops_*/test_dist_*/test_agent_*/test_llm_*/test_units_*/test_front_*`。

### 09:50–10:05 文档、验收与残余项
- `docs/review-response.md`：六类评审逐条对照（✅ 已修复 / 🟡 部分 / 📝 设计说明），并列明长期项。
- `docs/operations.md`：TLS、`sfo url`、多用户、沙箱、通知、指标、备份恢复、SQLite 迁移、mDNS、冷备、单元/能力控制面。
- `README.md`：能力/skill/plugin/MCP、真实模型路由/流式/配额、安全模型、运维命令、诚实边界更新。
- `docs/architecture.md`：扩展契约、新事件目录、新配置 section、非目标/长期项、§15 子系统实现。
- `docs/security-fix-plan.md` §14：reviewer fs.write、lease 作用域、审计脱敏、launch token、DNS 固定 IP 标记完成；新增 §14.1 安全增补记录与残余风险。
- 全量测试目标：见最后一次 `pytest` 输出；所有新增模块 `python -m compileall` 通过。

### 10:00–10:20 工人反馈：项目入住设施、失败语义与读预授权
- 背景：一位工人在空项目 workspace 里的反馈——缺门牌/目录骨架/种子任务/自检入口，
  读动作频繁弹审批，失败只有 `failed` 且 `error` 为空，事件无法按 agent/时间回放。
- **策略边界修复**：`PolicyEngine.workspace_for` + `workspace_resolver`，`ApprovalBroker`
  的风险与 `path_prefix` 授权改用项目真实 workspace；接入项目（attached-ro/rw）里的
  `fs.read/fs.list` 回到 low 自动放行，写仍 medium 人审，未知/非法 id fail-closed。
  提交：`8abde18` `fix(policy): use attached project workspace for risk and approval scopes`。
- **失败语义**：Agent 新增终态 `blocked`（缺 scope/workspace/任务、max_steps、超时、
  工具上限、连续失败），`failed` 只留给执行错误；两者强制非空 `error` + `error_code`；
  runner 在 claim 前 preflight；事件 `agent.blocked` 独立；派工强制 project_id 且
  workspace 存在；UI 的活动/结束筛选与顺序同步。
- **项目入住包**：新增 `stackflowos/projects/onboarding.py`（brief.md、固定目录、种子
  任务、记忆初值、只读接入拒绝写入）与 `stackflowos/projects/health.py`（14 项检查 +
  `ready/not_ready_reasons/next_actions/fix`）。创建项目自动入住；接入项目只做只读
  巡检 + 状态侧种子；`POST /api/projects/{id}/onboard` 幂等补齐。
- **自检入口**：Agent 工具 `project.health`；RPC `project.health`（按 principal 带 agent
  binding 检查，单位只能看自己项目）；`GET /api/projects/{id}/healthcheck`；
  CLI `sfo project health`（离线只读）与 `sfo project scaffold`（只写 workspace）；
  项目详情新增「入住自检」卡（ok/warn/fail、fix、补齐/重检按钮）。
- **读预授权与记忆**：`security.auto_allow_low` 默认生效（读类自动放行）；`memory.list`
  RPC/工具/角色授权；Runner view、LLM compact state、Agent 对话上下文注入项目记忆。
- **事件回放**：`EventLog.query` 支持 `agent_id/source/types/since_ts/until_ts`；API
  `/api/events` `/api/console` 与工具 `event.query` 接线；新增 `sfo events` 命令行。
- **文档**：新增 `docs/onboarding.md`；更新 `README.md`、`docs/architecture.md`
  （§5.7 事件、§6.2 workspace 边界、§7 入住、§8.1 blocked/failed）。
- **测试**：新增 `test_projects_onboarding/health`、`test_project_onboarding_app`、
  `test_attached_workspace_policy`、`test_event_replay`；更新 runner/supervisor/limits/
  queue/attach/event-trust/rpc-scope 断言；全量 **1152 passed + 623 subtests**（2 skipped）。
- **提交**：`f6ae4c6` `feat(onboarding): project kit, health check, blocked/failed split,
  replay filters`；`6f99e86` 文档；`3768e0d` 统一 `agent.spawn` RPC 的项目 scope 守卫；
  `906351b` `fix(agents): use the LLM brain when routes or fallback are configured`
  （并行阶段遗留的 5 行修复）。

### 10:20–10:30 最终验收
- 全量测试：`/tmp/sfo-venv/bin/python -m pytest -q` → **1152 passed, 2 skipped, 623 subtests passed**（~96s；2 skipped 为真实组播/pyzmq 可选路径）。
- `python3 -m compileall -q stackflowos tests`、`git diff --check`、所有 `webassets/js/*.js` 的 `node --check` 通过。
- 端到端：`stackflowos demo --until-done --no-web` 在临时 state 下完成 7 个任务并产出 workspace 文件。
- 远程/TLS：本机自签证书启动 `hub --tls-cert/--tls-key --port 18999`，`stackflowos url` 经 control socket 铸造一次性 URL → HTTPS `?token=` 兑换 303 + HttpOnly cookie → `/api/health` 200；第二次兑换被拒绝。
- 清理：停止遗留的仓库 `.stackflowos` hub 进程，避免占用 17800；工作树只保留文档变更。
- 团队看板：task-1…task-7 全部 completed；7 个 teammate 已停止，无后台任务。

## 2026-11-24（下午）自治闭环：巡检 / 派工 / 代理审批

### 11:30–12:00 设计与契约
- 目标：让 OS 自己巡系统、自己派工、自己批审批，但不是"系统给自己无限放权"——
  由人预授权围栏 + 配额 + 审计 + 急停。
- 新增 `docs/team/autonomy-plan.md` 作为并行契约（文件所有权、模块接口、事件/API、
  验收）；4 个 teammate 并行：patrol / guard（dispatcher+guardian）/ api / front。
- 新增配置段 `autonomy`（24 个字段，默认全关；枚举/上下界/capability 白名单/
  shell 正则可编译校验；删除/系统/项目管理类能力禁止进入自动审批白名单）。
- 新增 `stackflowos/autonomy/`：`models.py`（Finding/DispatchHint/PatrolReport/
  fingerprint）、`service.py`（loop/状态/`run_patrol`/`status`/`configure`）、
  `patrol.py`、`dispatcher.py`、`guardian.py`、`api.py`；`extensions.py` 注册为第
  15 个扩展，挂 `app.autonomy`，贡献 `autonomy.0` 单元。

### 12:00–13:30 四个工作流交付
- patrol：12 项只读检查（hub/unit/project/health/task.idle/stalled/agent.failure/
  approval.pending/denial/lease.orphan/failure burst），Snapshot+纯函数，
  fingerprint 稳定，20 个测试。
- guard：Dispatcher（off/tasks/agents、fingerprint 去重+冷却、小时配额、自治在岗
  Agent 上限、每轮 5 动作、建任务/派工失败隔离、每 fingerprint 5 次尝试上限）；
  Guardian（pending/agent-*、capability 白名单+硬拒绝、风险上限、项目/角色/在岗数、
  workspace 路径且非 `.git`、shell 正则+cwd+控制符、域名、人类否决冷却、小时配额、
  min_age；enforce 走 `decide_approval(mode=once, by=autonomy:guardian)`）；
  62 个测试。
- api：`GET /api/autonomy[/status]`、`POST /api/autonomy/patrol`、
  `PATCH /api/autonomy/policy`，读需认证、写需 operator；16 个测试。
- front：Dock「自治」应用（状态卡/发现/派工/审批/策略表单/倒计时/移动端），
  `#autonomy` 深链，zh/en 632 键，13 个静态测试；截图 `docs/img/autonomy.png`。
- Lead：操作员工具 `autonomy.status/patrol/configure`、CLI `sfo autonomy
  status|patrol|set`、服务测试、配置测试、真实 App 闭环集成测试。

### 13:30–14:05 集成、真实闭环与验收
- 新增 `task.review`（review 无人处理 → 派 reviewer）与 `task.blocked`（报告，
  不派工）检查，补 7 个测试；observe 建议事件按 request_id 去重，避免每轮刷屏。
- **真实两小时无人值守闭环**（临时 state，mock LLM，17888）：753 轮巡检、0 错误、
  4 次自主派工（architect/researcher/coder/tester），10 次代理审批（fs.write、
  agent.spawn），项目 p-1 到 76%（2 done / 3 review / 1 blocked）。
  重启加载新检查后再派 3 个 reviewer，t-1/t-3 评审完成；剩余阻塞项被
  `task.blocked` 正确报告。截图 `docs/img/autonomy-live.png`（767 轮巡检、3 项待处理）。
- 全量测试：**1307 passed, 2 skipped, 680 subtests passed**（94.5s）。
- `compileall`、`git diff --check`、`node --check` 全过。
- **真实 provider 缺陷**：live 网关对工具名 `fs.read` 返回 HTTP 400
  （`^[a-zA-Z0-9_-]+$`）。新增 `provider_tool_name()`：schema 发 `fs_read`，
  消费端映射回 `fs.read`，native 历史也回写安全拼写；直连网关验证返回
  `fs_read` 工具调用；补 11 个测试并更新 3 处旧断言。全量 **1319 passed,
  2 skipped, 680 subtests**。
- 提交：`303c3cf` 配置/数据形状/服务骨架；`dbe1b46` 操作员工具/CLI/测试；
  `03443cb` patrol+dispatcher+guardian+API；`bbb59f9` 前端；
  `3a263c1` review/blocked 检查与文档；`8e3ea87` provider 工具名修复。
- 上线：live hub（17800，systemd）备份后重启，`autonomy.enabled=true,
  dispatch_mode=agents, approve_mode=enforce`（fs.write/agent.spawn，risk≤medium；
  shell/删除/系统/项目管理仍人审）。首个真实 reviewer 在工具名修复前失败，
  修复后网关直连验证通过；该失败作为 `agent.failure` 留在巡检报告里。
- 残余：权限不足的 agent 被拒后若一直重试会消耗派工尝试（5 次后停）；
  guardian 只按 (角色, capability) 尊重人类否决，未细化到具体路径/命令；
  自治不自动完成项目（done 仍是人的动作）；单 hub 假设、配额重启可能轻微超限。

### 14:10–15:05 Web 控制台改用 Astryx 重写（第一波）
- 决策：旧控制台（原生 JS/CSS，无构建）停止演进，新建 `webui/`——React 19 +
  Astryx 设计系统 + Vite；构建产物仍写入 `stackflowos/webassets`，运行时零 Node
  依赖。核心屏（对话/项目/Agent/单元/审批/事件/自治/设置）并行重写中。
- 地基（lead，已提交 `05cc640`）：Astryx neutral 主题（明/暗/跟随系统）、AppShell +
  TopNav + SideNav、hash 路由（兼容旧 `#agent/<id>` 深链）、api 客户端、
  不可变 store + SSE reducer + `useStore` selector、i18n（导出旧字典 632 键 +
  每屏独立 keys 模块，`import.meta.glob` 自动合并）、会话/401 门、toast 桥、
  移动端 TopNav 收敛、`webui/README.md` 架构与规则。
- fixture：`scripts/ui_mock.py` 补齐会话/LLM/能力/skills/plugins/MCP/autonomy/
  单元详情探针动作/审批详情/项目 health·onboard·access·git/单 Agent 对话等
  端点与种子数据；ticker 重复文案改为覆盖，截图不再是一墙重复。
- CSP：Astryx 运行时注入一段 position-try 样式表并用内联 CSS 变量传尺寸，
  `style-src 'self'` 会把两者都拦掉（overlay 定位静默失效）。改为
  `style-src 'self' 'unsafe-inline'`，`script-src` 仍为 `'self'`；注释写明
  理由（CSS 不能执行脚本、UI 全部 text 渲染）。
- 对话屏（lead）：Astryx `ChatLayout/ChatMessage*/ChatComposer` + `Markdown`，
  流式草稿/思考态、乐观发送、快捷建议空态；右侧「现场」面板（项目卡/在岗
  Agent/事件 ticker）均深链到完整屏。明暗与 420px 移动端截图通过。
- 团队：5 个 teammate 认领 task-1…task-5 并行重写其余屏幕（写作用域互斥：
  `webui/src/screens/<x>/**` + `webui/src/i18n/keys/<x>.ts`），约定不 commit、
  共享层改动先报 lead。

### 15:05–15:35 集成：构建产物替换、门禁重写与截图
- 五个屏幕（项目 / Agent / 单元+事件 / 审批+自治 / 设置）全部回收；全仓
  `tsc --noEmit` 通过后执行 `scripts/build_webui.sh`：`stackflowos/webassets`
  只剩 `index.html + assets/`（含 Figtree 字体、按屏懒加载 chunk），旧
  `webassets/{css,js}` 删除；hub 静态托管路径与 SPA 回退不变。
- 集成修复：任务看板空状态组收成一行、进度头两端对齐；`LayerProvider`（toast
  视口不再告警）；Astryx `InternationalizationProvider` 接入随界面语言切换的
  zh-CN/en 组件文案；data-URI favicon 消除 404。
- CSP：`style-src 'self' 'unsafe-inline'`（Astryx 运行时注入 position-try 样式表 +
  内联 CSS 变量），`script-src` 仍 `'self'`；生产 CSP 头下浏览器复检 0 violation。
- 测试重写：新增 `tests/_frontend.py`（解析 TS 源码），`test_web_assets.py` 改查
  构建产物/哈希/无外部资源/API 契约/设计系统约束，`test_front_{i18n,units,
  session_llm,autonomy}.py` 改查屏幕能力面与字典完整性；全量
  **1290 passed, 2 skipped, 680 subtests passed**（前端门禁 43 个）。
- 截图全部更新：`docs/img/{home,projects,project,agents,agent-chat,units,approvals,
  events,autonomy,settings,mobile,agent-chat-mobile}.png`。
- 运行注意：live hub 需要重启一次才会下发新的 CSP 头（静态文件已即时生效）。

## 2026-11-26

### 01:50–02:15 文档一致性：修正 self-hosting/dist，新增 known-limitations
- 按审计第 9 节逐条 `grep` 读代码复核，不照抄审计文字。`docs/self-hosting.md` §5
  四条过期表述改写：沙箱可选（`security/sandbox.py`、`agents/sandbox.py`，默认
  `off`、Landlock 只管写/TCP、bwrap 可降级 unsandboxed）；设备发现可选
  （`transport/discovery.py::build`/`discover_hubs`，`cluster.discovery=mdns`）；
  事件流有 gzip 轮转/跨归档回放（`l2/eventlog.py`）；`attached-rw` 可用
  `security.workspace_git` 做每任务分支（`agents/workspace_git.py`，默认关）。
  单 hub 补充"冷备只等 `run/hub.lock`、无选主/复制/分片"。
- `docs/team/dist.md` §9.7/§9.11 改为"已接线"：`App._lease_acquire` 调
  `validate_resource_scope`，`App.health()` 聚合 eventlog/leases/extensions；
  附 `tests/test_dist_leases.py`、`tests/test_dist_health.py` 回归路径。
- 新增 `docs/known-limitations.md`：10 条确认保留的架构限制，每条含
  **限制/影响/现状证据（路径::符号）/缓解/是否计划内**；覆盖单 hub 冷备、同 uid
  非容器沙箱、审批/插件同进程与 permissions 不强制、内存会话/重启重登/长期
  Bearer、JSON 无事务+不双写+fencing 尽力而为+租约 TTL+fencing、备份非一致快照
  （config.json 默认脱敏、`include_secrets` 可选）、delta 临时不可回放、无 OTel/
  指标重启归零/通知尽力而为、测试 skip 缺口、前端 i18n/单草稿/固定依赖图/移动端。
- 链接：README「边界与已知限制」、self-hosting §5、dist.md §9 均指向
  `known-limitations.md`；`docs/operations.md` §6 补 `sfo_http_requests_total` 只
  统计经过 API 路由的 `/api/*` 的口径；`docs/team/ops.md` §4/§9.8 同步备份
  config.json 默认脱敏的行为。
- 未改任何 `.py`/`.toml`/`tests/`；未 `git add`/`git commit`。

### 02:15–02:25 审计九节问题修复：7 个工作流并行交付与集成门禁
- 把审计拆成 7 个共享任务（W1 LLM / W2 Web 与可观测性 / W3 安全沙箱与备份 / W4 文档 /
  W5 存储一致性 / W6 测试与打包 / W7 编排），7 个 subagent 并行、写作用域互斥、全部不
  commit，由 lead 统一集成。
- W1：worker 启动绑定共享 state_dir，worker 的 LLM usage/成本/预算在主状态可见（文件桥接
  写前 refresh）；主 `LLMCfg` 增 `price_per_1k_input/output`、`circuit_threshold/circuit_cooldown_s`
  （默认 0/3/30，行为不变）；预算/裁剪/截断统一 `estimate_tokens`；流式已输出后失败抛
  `StreamInterrupted` 且不再 failover 重放（`tests/test_llm_usage_bridge.py` 14 例）。
- W2：`/api/units?include=brief|descriptor` 生效（未知值 400）；列表与 summary 同源控制面
  有效状态并带 `state_source/staleness`；operator 拒绝 403；`sfo_agent_queue_depth` 无来源为
  -1 + `sfo_agent_queue_known`；skills/capabilities 支持 limit/offset；HTTP 计数口径写进 HELP。
- W3：沙箱能力矩阵 + 启动审计（不可用降级 UNSANDBOXED 告警/事件；本机实测 Landlock 可用
  abi=8）；备份 `config.json` 默认脱敏、`include_secrets` 显式明文、restore 回填；插件高危
  permissions 加载审计；审批超时 `approval.timeout` + 有界升级队列。
- W4：self-hosting §5、team/dist §9.7/§9.11 按代码改写；新增 `docs/known-limitations.md`
  10 条；README/operations/ops.md 同步。
- W5：fencing 落盘失败计数进 health/metrics；`storage.consistency.verify_divergence` 只读
  分叉检查 + CLI；transient（`*.delta`）回放显式跳过并计数；migrate dry-run 不再建空库。
- W6：dev extras=pytest+pytest-subtests、`[tool.pytest.ini_options]`；`tests/conftest.py`
  tmp/socket helper（>100 字节 skip 带原因）；`scripts/test-report.sh` 跳过汇总。
- W7：`App.start()` 末尾 `supervisor.resume_queue()`，重启后已持久化排队任务主动 drain +
  `agent.queue_restored`；`rollback(ref, force=False)` 对 dirty 工作区默认拒绝
  （`GIT_WORKSPACE_DIRTY`），force 时 stash 到 `refs/sfo-rollback-stash/*`。
- Lead 集成补线：`agents/git_api.py` 转发 `force` 并把 dirty 映射为 409 + 结构化 detail；
  `hotreload.LLM_RUNTIME_FIELDS` 增收价/熔断字段；`observability/metrics.py` 增
  `sfo_lease_fencing_persist_failures_total`、`sfo_eventlog_replay_skipped_transient_total`；
  `sfo backup --include-secrets`。
- 全量门禁：`/tmp/sfo-venv/bin/python -m pytest -q` → **1388 passed, 3 skipped, 680 subtests**
  （98.9s；3 skip 为真实组播 / pyzmq / 本解释器缺 pytest-subtests）。
- 未修、已记录：单 hub 无选主/复制/分片、worker 同 uid 非容器、审批/插件同进程、JSON 无
  事务与不双写、无 OTel、跨主机 worker usage 桥、units drain 无在途计数。见
  `docs/known-limitations.md`。

### 10:25–10:45 系统助手「变傻」两处缺陷修复；p-3 下达改造任务
- 现象：10:23 对话里发「给StackFlowOS项目下达任务，改造它…」，系统助手回了状态卡；
  下一句「？」报 `ValueError: invalid literal for int() with base 10: 'high'`。
- 根因（可复现，不是模型能力问题）：
  1) `ChatService._detect_intent` 只要消息出现「状态」就命中 status，长指令被吞；
     该消息里恰好有「状态摘要」，于是完全绕过模型。
  2) `OperatorTools._task_create` 裸 `int(args.get("priority"))`，模型传 "high"
     直接抛 ValueError，chat 只能把异常原文回显。
- 修复（cca6ef2）：
  - 查询型 intent 只对「短且无动作词」的消息生效（`_looks_like_lookup`），其余交给模型；
  - 状态卡补 blocked/todo、停摆告警、失败/阻塞 Agent 计数，「在推进」不再用于停摆项目；
  - brief/goal 进提示词时按句读截断（不再切出孤零零的 "l"）；未映射工具结果的兜底
    从「操作完成。」改成如实说明返回字段；
  - priority 接受 low/normal/high/urgent 与数字串，非法值返回 BAD_REQUEST；
  - aggregator 提示词改成四段 ≤400 字，禁止抄备注/事件原文与「来源：」类元数据。
- 数据：p-3 brief 通过 `PATCH /api/projects/p-3` 重写为四段 244 字（运行中的
  hub 以内存为准，直接改 projects.json 会被覆盖；改前备份在
  `.stackflowos/tmp/projects.json.bak-20261126-103625`）。
- 运维事实：hub 由 systemd user unit `stackflowos-hub.service` 托管（Restart=always），
  `kill` 后 3 秒内自动重启；手动再拉一个会因 `hub.lock` 失败（本次已发生，无副作用）。
  登录用 `stackflowos url` 重新取一次性 URL（cookie 按进程签名，重启后旧 cookie 失效）。
- 任务：p-3 新增 t-16（对话状态卡显示上下文用量）、t-17（解阻塞 t-13、重跑 reviewer）、
  t-18（brief 质量闸门：healthcheck 拦截备注/元数据/超长）。
- 验证：新增 9 例回归测试；全量 1397 passed / 3 skipped / 680 subtests；重启 hub 后
  「现在的进度怎么样」返回「阻塞 1」+ 停摆告警 + 「失败/阻塞 7 个」。

### 11:00–11:30 对话体验修复：对象级路由、自述护栏与进度口径（团队模式）
- 现象（10:49–10:51 对话）：①「你现在觉的怎么样」被答成 p-3 仪表盘；②「现在看到有一个
  coder 工人 5在工作，它在做什么」仍回同一张卡；③10:49 模型把 10:23 的
  `操作失败：ValueError: invalid literal for int() with base 10: 'high'`（operator 层
  真实回显）改口说成"我自己编的"，并把 10:36 已修好的 brief 复述成"还脏、带截断的 l"；
  ④进度 67%→41% 被误读成倒退（实为 t-16/17/18 加入后加权分母变化）。
- 根因：`ChatService._detect_intent` 关键字抢答（状态/进度/在做什么/怎么样）→ 模板卡，
  `_looks_like_lookup` 只看长度 + 动作词黑名单，而"在做什么"本身就是关键字，所以点名工人
  的短句被吞；status 无"系统对象"门槛，8 字的"你觉得怎么样"也命中；`_llm_reply` 没有
  自述证据规则；状态卡只显示加权百分比、不显示分母。
- 修复（`chat.py`）：自问句护栏前移到 create/attach 之前；新增 `agent_detail`/
  `task_detail` 与 `_entity_ref`/`_agent_candidates`/`_agent_detail_text`/
  `_task_detail_text`（身份、手上任务、最近一句话、卡口审批、结束原因）；`_DETAIL_CLUE_RE`
  正向线索——点名对象还要"在问"才走详情卡，祈使句（"工人 5 汇报一下""把 t-18 的备注补一下"）
  交模型；`_ROLE_IDS` 覆盖 architect/assistant 并由测试与 `ROLES` 对齐；量词排除
  （"评审 2 条意见"不是 2 号评审）；状态卡改「进度 41%（完成 2/6）」+ 加权脚注；
  `_chat_context` 注入在岗工人最近发言与 `stalled_agents`（含 error），使"它怎么了"有据可答；
  `_llm_reply` 增加自述/数字规则（「操作失败：」「处理失败：」「这个操作没做成：」
  「我这边出了点问题：」前缀算系统回显，其余历史不作证据）。
- 修复（`roles.py`）：汇总员 brief 进度改为「完成 x/y（加权 p%）」并要求 p% 原样使用
  `project.get` 的 progress；助手提示词自述规则收敛，消除"确认自己幻觉"与"否认系统回显"冲突。
- 测试：`tests/test_chat_routing.py` +20 例（路由、渲染、architect、量词、祈使句、
  stalled_agents、口径、无副作用）；全量 **1417 passed / 3 skipped / 697 subtests**。
  verifier 用 HEAD 导出做回退对照，证明新用例在旧代码上会红（真钉住），并抓出 P0：
  architect 角色漏配，点名即退回仪表盘。
- 团队：lead 实现 chat.py；prompt-scribe 改 roles.py；test-scribe 写契约测试；
  verifier 两轮只读对抗验收（第一轮 35 条探针，第二轮复验 P0/P1 与 7 条 P2）。
- 运维：`systemctl --user restart stackflowos-hub.service` 加载新代码（systemd
  Restart=always，`/healthz` 200）；重启后旧登录 cookie 失效，用 `stackflowos url` 重取。
- 残余（不阻塞）：`_chat_context` 最坏约 2.1k 字符；offline/mock 下实体详情可用但开放式
  追问仍兜底；新角色需同步 `_ROLE_IDS`（有测试钉住）；两条提示词仍是两份拷贝，改动要成对。

### 17:00–17:30 pi 屏「刷新一下历史就没了」：spawn 不续接会话（pi_agent）
- 现象：pi 屏 `#/pi/p-3` 聊到一半，刷新页面（或过一阵再看）历史全空，只剩输入框。
- 证据链（只读核查，未重启生产 hub）：
  1. `ps` + `.stackflowos/pi/p-3/` 里躺着 **3 个孤儿会话文件**（14:29 / 16:11 / 17:14），
     内容都完整（26KB / 586KB / 99KB），但只有最新的那份被当前进程使用。
  2. `.stackflowos/logs/stackflowos.log` 对上了这个节奏：
     `14:29 pi rpc started (pid=220233)` → `15:14 pi rpc reaped idle` →
     `16:11 started (pid=341259)` → `16:52 reaped` → `17:14 started (pid=429281)`。
     即进程是被**空闲回收器**按 `session_ttl_s=1800` 收掉的，不是刷新杀进程。
  3. 拿真实 pi 实测（`/tmp/pitest`）：同一 `--session-dir` 连起两次，
     第一次 3 条消息，第二次 `get_messages` = **0 条**、新开一个 `.jsonl`。
     `--continue --session-dir` 能续上；但**换 cwd 后 `--continue` 静默开新会话**；
     `--session <path>` 在任何 cwd 下都能精确续上。
- 根因：`PiRuntime._spawn_command` 只传 `--session-dir`。该参数只决定**存到哪**，
  不负责**续上**——每次 spawn 都是新会话，于是进程被回收/淘汰/崩溃/hub 重启后，
  `/api/pi/thread` 返回空，前端 `refresh()` 如实显示「没有历史」。
  进程表被当成了真相源，而真正的真相源（`.jsonl`）从来没被重新打开。
- 修复（`stackflowos/pi_agent/runtime.py`）：
  - `_resume_target(project_id)`：在 `<state>/pi/<project_id>/` 里挑 mtime 最新的非空
    `.jsonl`；`_spawn_command(..., resume=)` 追加 `--session <它>`。续接目标曝光在
    `PiProcess.resumed_from` 与 `/api/pi/status` 的 `resumed_from` 字段、启动日志里。
  - 兜底：续接启动失败（文件被删/损坏/cwd 已变）→ warning + 以新会话重试一次，
    不让一个坏文件把整屏打成 503。
  - 顺手修掉两个同样会「丢历史」的漏洞：`busy` 标记（发 `prompt` 置位、
    `agent_settled` 清位）让空闲回收器不再杀进行中的回合；任何协议记录都刷新
    `last_used`，长工具调用里的静默不再被算作空闲。
- 验证：`tests/test_pi_agent.py` 新增 5 例（续接选最新非空文件、空目录不带 `--session`、
  坏文件兜底重试、忙时不回收、settle 后 busy 归零）；旧例 `test_idle_process_is_reaped`
  改为先等 `pi.settled`（原来靠「立刻可回收」的时序，现在被 busy 挡住了）。
  真实 pi 走 runtime 代码路径实测：`resumed_from` 命中旧会话，`get_messages` 回 3 条，
  `sessionFile` 与旧文件一致。全量 **1434 passed / 1 failed / 3 skipped**，
  唯一红的是 HEAD 上就红的 `test_front_i18n`（pi 屏缺 abort/new_session 按钮，
  与本次改动无关）。
- 残留：会话续接后，硬杀 hub（SIGKILL）留下的孤儿 pi 子进程仍会写同一份 `.jsonl`
  （systemd SIGTERM 路径不存在此问题），已写进 `docs/team/pi.md` §2。
- 待 operator 执行：`systemctl --user restart stackflowos-hub.service` 才会加载新代码；
  重启后 p-3 会自动续上当前会话（最新 `.jsonl`）。

### 17:35–17:55 对话助手看不见 pi：单元只报计数、unit.list 只回个数（chat/operator）
- 现象（operator 复述，17:32）：问「系统里应该有 pi agent，你能看到吗」，助手答「本轮注入的状态里没有
  pi agent …… 线程 15 个单元（system 7 / service 8 / worker 0）」，把「项目 agents 名册里没有 pi」
  说成了「系统里没有 pi」。
- 核查（只读）：`GET /api/units` 里 `pi.0` 明明在——`kind=pi`、`tier=service`、`state=ready`、
  `meta.processes=1`、abilities `pi.prompt/abort/session`，而且它就在助手自己念的那 8 个 service 里。
- 三处真缺陷：
  1. `session/chat.py::_chat_context` 的 `units` 只有 `total/online/by_tier` 计数，没有 unit_id/state/reason，
     于是「pi 在不在」「哪个单元挂了」只能靠猜。
  2. `session/chat.py::_explain_tool_result` 的 `unit.list` 只渲染「在线单元 15 个。」——工具 spec 却写着
     「列出在线单元」，属于有工具名、无内容，比没工具更坏（会诱导「我查了，15 个」）。
  3. 更深一层：`session/operator.py::_unit_list` 只查 `app.registry.list()`（只有 spawn 出来的 worker），
     `sys.0`/`llm.0`/`pi.0` 这些服务单元根本不在返回里。所以就算助手真调了工具，也永远看不到 pi。
- 修复：
  - `_chat_context.units` 增加 `list`（unit_id/kind/tier/state/project_id/reason/processes，
    services 优先、worker 最多 8 条、总量 24 条封顶）与 `problems`（state ∈ `PROBLEM_STATES`）。
  - `unit.list` 渲染成 `unit_id[kind/state]（reason）` 列表；空列表如实说 0 个。
  - `operator.py::_unit_list` 改走 `app.unit_cards()`（sys/service/worker 全量），支持 `kind`/`project_id`
    过滤；**worker 走的 sys 动作 `unit.list` 不动**，仍按项目收窄（`tests/test_rpc_scope.py` 钉住）。
  - 系统提示加一段口径：`agents` 是项目工人名册，系统服务只在 `units` 里（project_id=null），
    worker 层为 0 ≠ 没进程；问服务在不在先看 `units.list`。
  - `_status_text` 顺手补「异常单元：`pi.0`（degraded：…）」一行，并把在线判定换成
    `units.control.ONLINE_STATES`/`PROBLEM_STATES`（禁用的 autonomy.0 不再被算成异常）。
- 验证：新增 6 例（上下文列全单元、异常单元带 reason、unit.list 渲染含 unit_id、
  `_status_text` 报异常单元、系统提示含两套名册、operator `unit.list` 含 sys.0/llm.0/pi.0 且 kind 过滤生效）；
  真实 App 快照实测 `_chat_context` = 1962 字节、`pi.0` 行含 `reason`/`processes`。
  全量 **1440 passed / 1 failed / 3 skipped**（红的那条仍是 HEAD 上就红的 `test_front_i18n`）。
- 待 operator 执行：`systemctl --user restart stackflowos-hub.service`。
- 补记（17:48）：operator `unit.list` 现在叠加控制面有效状态（`unit_control.state_of`），
  手工 disable 的服务不会再被当成 ready；补一例测试（`sync_state("pi.0","disabled")` → 输出 `disabled`）。

### 15:20–15:50 对话助手接上 agent loop（不再是"一问一次工具"的残缺形态）
- 起因：operator 问「stackflow 到底有没有 agent loop」。核查结论：**工人有** loader
  （`agents/runner.py::run` 的 `while True`，生产事件流里 144 条 `agent.step`，
  单个 agent 最多 38 步），**对话助手没有**——`session/chat.py::_llm_reply` 一次
  `complete()`、最多解析一个 JSON 动作、执行一次就渲染。所以"先查再修再验"这类
  诉求根本做不到，上一轮"看不见 pi"也有这个成分。
- 改动：
  - `chat.py`：新增 `_agent_loop()`（决定→调工具→回灌→再决定），**原生 tool_calls
    优先**、旧 JSON 协议兜底；一批多个 tool_call 顺序执行；工具结果 = 渲染摘要 +
    `data`（上限 6000 字符）；每步写 `chat.step` 事件。
  - 三个上限：`MAX_CHAT_STEPS=6`、`CHAT_LOOP_BUDGET_S=240s`、**同调用重复即停**
    （同工具同参数第二次出现就返回上一步结果 + 说明，模拟"卡住的 agent"，而不是把
    步数烧完）；步数用尽如实说"用满了 N 步"。
  - `operator.py`：新增 `native_tool_schemas()`（整本封闭目录 → OpenAI schema）、
    `tool_names()`；`unit.list` 增加 `tier` 参数并在 `kind` 收到 tier 词
    （system/service/worker）时按 tier 过滤 —— 真实模型第一轮就撞到这个坑：
    `kind=service` 返回空，它据此怀疑整张单元表。
  - `ai/providers.py::_tool_parts`：`"string?"` 记为**可选**参数（以前全部塞进
    `required`，模型只能瞎编）。顺手清掉 `docs/architecture.md` §8 里
    "助手工具仍受审批约束"这句与 §6.4 矛盾的旧话。
  - 流式：`_agent_loop` 按步转发 text delta，一旦该步出现 `tool_call` delta 就停
    （中间"我查一下"是有效反馈，后面的参数流是噪音）；`_reply` 增加后缀判断，
    避免把已经流过的最终答案再补一遍。
- 验证：新增 `tests/test_chat_agent_loop.py` 11 例（多步、批量、未知工具自纠、
  卡住即停、步数上限、工具失败可观测、legacy JSON 协议、无 operator 时退化、
  schema 线名/可选参数、tier 词、空筛选文案）；全量 **1451 passed / 1 failed /
  3 skipped**（仍是 HEAD 上就红的 `test_front_i18n`）。
  真模型（deepseek-flash，原生 tools）实测：一轮 2–3 步、4 次工具调用，
  且模型自己发现了 `kind=service` 返回 0 的 bug（已修）。
- 待 operator 执行：`systemctl --user restart stackflowos-hub.service`。

### 16:30–17:10 pi 屏流式更新把网页打崩（前端）
- 现象（operator）：pi agent 跑对话时 StackFlowOS 网页崩溃。
- 复现（headless Chrome + 本地临时 hub + 真实 1.2MB 会话 + 合成 `pi.delta` 洪水，A/B 同一套脚本）：
  | bundle | 2 delta/s | 60 delta/s |
  |---|---|---|
  | 旧产物 | 77 帧/2s（约 40fps），0 错 | **150s 超时无返回 = 标签页卡死** |
  | 修复后 | 121 帧/2s（60fps），0 错 | 121 帧/2s，0 错 |
  旧产物在 60/s 下报 `Minified React error #185`（Maximum update depth exceeded），
  dev 产物给出完整信息：`[store] listener failed` ← `applyEvent` → `setState` → `forceStoreRerender`，
  随后主线程不再响应 `requestAnimationFrame`。
- 根因：`usePiSession` 把每个 `pi.*` 事件直接 `setDraft`，于是**每个 delta 都整屏重渲染**；
  一个长会话已是 8000+ DOM 节点，60 次/秒的渲染把 React 逼进嵌套更新上限，标签页被卡死。
- 修复（`webui/src/screens/pi/`）：
  - `usePiSession.ts`：pi 事件先进 `pending` 缓冲，`DELTA_FLUSH_MS=90ms` 合并 flush
    （`MAX_PENDING_EVENTS=400` 突发提前 flush）；`pi.settled` 立即 flush，最终消息不会延迟；
    切项目/卸载时清定时器。
  - `index.tsx`：`MessageRow` 改 `memo`，已完成的对话元素用 `useMemo` 固化身份——
    delta 只重渲染草稿子树，8000 个历史节点不再参与 diff；草稿文本 `clip(…, 24000)` 封顶。
  - 产物已重建到 `stackflowos/webassets`（`index-BkJMEXhG.js`，hub 每次请求现读，**不用重启**）。
- 测试：`tests/test_front_pi_stream.py` 4 例（合并窗口存在、`setDraft` 只在 flush 里、
  历史列表 memo、草稿截断）。

### 17:10–17:35 助手补上 shell（操作员权限，但带护栏）
- 诉求（operator）："助手竟然没有 shell 权限，它应该是 stackflowos 中权限最大的"。
- 事实核查：`OPERATOR_TOOLS` 里确实没有 `shell.exec`，而 §6.4 又写着"助手是操作员的代理"，
  两处自相矛盾；worker 侧有 `shell.exec`（`agents/tools.py:1529`，带 landlock/timeout/裁剪）。
- 实现：新增 `stackflowos/session/shell.py::run_shell()`（不复用 worker 的 executor，避免把
  审批/租约语义带进 operator 路径）：超时钳制 + 进程组 SIGKILL、stdout/stderr 各 200KB 上限
  并统计丢弃字节、子进程环境剔除密钥类变量、`security.sandbox` 非 off 时走同一套
  `wrap_shell_command`。`operator.py` 增 `shell.exec(command, cwd?, timeout_s?)`，
  `security.allow_shell=false` 时整体关闭，每次调用照旧写 `operator.action`；
  `chat.py` 增加渲染（退出码/超时/输出/stderr/截断）。架构文档 §6.4 的边界描述同步改掉。
- 测试：`tests/test_operator_shell.py` 12 例（正常退出、非零退出、超时杀组、cwd 校验、
  密钥环境不继承、输出封顶、allow_shell 关闭、非法 timeout、env 过滤、clamp、
  端到端 prompt→tool→answer、目录里有 shell.exec）。

### 17:35–18:20 Agent 上下文管理 + SQLite 上下文库
- 事实核查：worker 的对话只在 `LLMBrain._history`（进程内存），`_trim()` 只会丢弃最旧消息，
  既不落盘也不摘要——worker 崩溃/被杀/hub 重部署，agent 之前的每一步都归零；
  `storage.backend=sqlite` 早已存在，但只接管 eventlog/memory/counters（+可选 projects）。
- 新增 `stackflowos/agents/context.py::AgentContextStore`：
  - append-only 行存储（`scope`=agent id，`kind`=message/summary，`message` 原始 dict，
    `tokens`、`ts`、`up_to`），复用 `SqliteBackend`（WAL + busy timeout，多进程各自写自己的 scope）；
  - `load()` 按预算取"摘要 + 未被压缩的消息"，用 provider 同一套 estimator；
  - `compact()` 只追加一条 summary 行并记 `up_to`，**不删除**被折叠的消息（审计可读），
    第二次压缩会把旧摘要链进新摘要；
  - `needs_compaction()` / `stats()` / `health()`。
- 接线：`LLMBrain(context_store=..., context_scope=agent_id)` 在 `__init__` 恢复历史，
  `_remember()` 统一落库；`next_action()` 开头 `await _maybe_compact()`——超阈值就让模型写
  一份进度摘要（目标/已完成与产出/失败原因/未完成/关键事实），然后按压缩后的历史继续。
  配置新增 `agents.context_backend|context_path|context_max_tokens|context_compact_at|context_keep_tail`
  并做范围校验；`units/worker.py` 每进程一个 store，worker 退出时关闭。
- 测试：`tests/test_agent_context.py` 12 例（顺序/scope 隔离/预算取尾部/压缩与保留/
  摘要链/无料可压/摘要失败不改历史/新进程续上/stats/health/消息落库/重启恢复/超预算触发压缩）；
  全量 **1479 passed / 1 failed / 3 skipped**（红仍是 HEAD 就红的 `test_front_i18n`）。
- 未做（分阶段）：agents.json / chat.json / approvals.json / rules.json / leases 仍为 JSON；
  已具备的路径是 `storage.backend=sqlite` + `sfo storage-migrate [--include-projects]`。

### 17:20–17:45 操作员环境 E1/E2/E3：分页、步数预算、受限 shell
- E1：`project.read` 增加 `offset/limit`（`max_bytes` 兼容别名），以文件真实 `stat` 返回
  `total_bytes/offset/next_offset/truncated`；UTF-8 中间字节会向后对齐。工具结果上限从固定
  6000 字符改为 `operator.max_tool_result_chars`（默认 64 KiB），单次可完整承接 16 KiB 页面。
- E2：新增 `operator.max_tool_steps`（默认 12、可热加载）；真正耗尽时返回
  `{"truncated":true,"reason":"max_tool_steps","remaining":[...]}`，分页读取会生成可直接续跑的
  `next_offset` 待办。
- E3：`shell.exec` 现在受 `operator.shell_commands` 白名单、危险模式拒绝、真实路径 cwd 约束、
  可配置超时/输出上限约束；成功、拒绝、超时都追加到 `logs/operator/YYYY-MM-DD.log`。
- 测试：`tests/test_operator_shell.py` 覆盖真实 UTF-8 字节分页、10 KiB 内容不被通用上限截断、
  白名单/cwd 逃逸/危险命令、日志、超时与进程组回收；`tests/test_chat_agent_loop.py` 覆盖
  truncated + remaining 结构。

### 17:45–18:00 worker 项目归属 E5：task 是权威资源范围
- 根因：`App._require_own_project()` 直接返回 RPC token 里的 `project_id`，没有先检查
  `principal.task_id`。worker/reviewer 的 task 已在 StackFlowOS，但凭证项目提示为空或陈旧时，
  scope 层在 capability 规则之前就拒绝，所以 `data.read principal="*"` 永远不会被求值。
- 修复：有效项目改为“principal.task_id 所属项目优先，task 缺失时才回退 token project_id”；
  跨项目 task/agent 检查保持不变，陈旧 token 不会变成第二个项目授权。
- 测试：`tests/test_rpc_scope.py::test_task_project_wins_over_a_stale_credential_project`
  覆盖错误 token project + 正确 task project 的 `task.list`/`task.update`，并确认仍不能访问其他项目。

### 18:00–18:15 对话上下文用量 E4：只显示 provider 实测值
- `Usage` 增加 `reported` 来源位：provider payload 带 token 字段时置真；仅为预算补上的
  `estimate_messages_tokens` 仍可参与限额，但 UI 标记为 `unavailable`。
- `ChatService.context_usage()` 暴露 `context_used/context_limit/turn` 及 prompt/completion/total；
  `/api/state` 新增顶层 `context`，轮数取已落库 user message 数。
- 前端 store 保存 `context`，现场栏新增“对话上下文”状态卡：有实测值显示
  `used / limit (%)`，否则显示“上下文：未提供”，避免把估算当真实数。
- 测试：`tests/test_state_context.py` 3 例覆盖 provider 实测、仅供预算的估算、provider 字段识别；
  `npm run typecheck` 通过。

### 18:15–18:25 助手运行参数进入 Web 设置页
- “设置 → 助手”新增可编辑项：`operator.max_tool_steps`、`operator.shell_timeout_s`、
  `operator.shell_commands`；同时只读展示作用其上的 `security.allow_shell` 与 `security.sandbox`。
- 保存走既有 `PATCH /api/config`，配置层继续校验范围并热加载；达到步数上限的回复会指出
  `operator.max_tool_steps` 及设置位置，不再只让操作员猜“继续”。
- 测试：`tests/test_front_operator_settings.py` 6 例和现有 chat loop 配置热加载用例通过。

### 18:25–18:45 P1 pi 页二次崩溃：事件游标 + settled 合并刷新
- 复现路径（纯逻辑与原代码时序）：持续接收 pi 流式事件越过 5000 个 id 后，
  旧逻辑执行 `seen.current = new Set()`；`events` 来自 store 的最新 300 条窗口，下一次
  effect 会把其中全部旧事件再次当作 fresh。若尾部含 `pi.settled`，还会触发刷新；密集 settle
  时每条都并发发出 state/thread/models/status 四个请求，并反复替换线程数组。
- 根因：清空 Set 使“旧事件窗口”重新折叠，settled 侧又没有 debounce/single-flight；
  delta 缓冲本身没有重复定时器，`refresh[projectId] → flush[refresh]` 的变化只发生在切项目，
  会由同一个 project-refresh effect 的 cleanup 清理。
- 修复：新增 `eventWindow.mjs` 的单调 seq 游标，cursor 一经推进不会因容量重置而回退；
  `pi.settled` 改为 150ms trailing coalesce + in-flight 合并，只请求 state/thread 两项，
  models/runtime 仅由初始/手动 refresh 拉取；切项目用 generation guard 丢弃旧请求回包。
- 回归：`webui/tests/pi-event-window.test.mjs` 实际跑 6000 事件（store 只保留 300），断言不再
  重放；另覆盖 dense settle 单飞、项目过滤。Python 前端护栏同步禁止恢复整 Set reset。

### 17:26–17:40 助手步数上限：默认提到 12，并在「设置 → 助手」里可改
- 现象（operator）：助手总说"用满了 6 步"，而 web 上找不到这个设置。
- 核查：`MAX_CHAT_STEPS` 当初是模块常量 6，只在 `app.chat.max_steps` 上留了测试用覆盖；
  `operator.max_tool_steps` 这段配置由并行的 `c351614` 补上（默认 12，1..64 校验），
  `chat._loop_max_steps()` 也已经优先读它——**缺的只是 UI**。另外 operator 正在跑的 hub
  是 17:18 启动的，配置里连 `operator` 段都没有，所以仍然按 6 步跑。
- 补上的东西（`5539735`，与并行 agent 的 settings 提交合并）：
  - 新增设置页第 5 个 tab「助手」（`#/settings?tab=operator`，`OperatorPane.tsx`）：
    单轮最大工具步数（1..64）、默认命令超时、shell 允许命令（逗号分隔），
    只提交改动字段；只读显示 `security.allow_shell` / `security.sandbox`。
  - i18n 中英各 18 个键；`PATCH /api/config` 热加载，不需要重启。
  - 步数耗尽时的回复现在会点名 `operator.max_tool_steps` 与设置页位置。
  - 测试：`tests/test_front_operator_settings.py`（6 例，含"每个键中英都在"）、
    `tests/test_chat_agent_loop.py` +2 例（配置热加载立即生效、非法值被拒）。
- 顺手修：`_explain_tool_result("project.read")` 在调用方没给 `offset` 时
  `offset + len(...)` 抛 `TypeError`（`test_attach_project` 因此红），改为有 offset 才拼 true stat。
- 验证：headless Chrome 打开 `#/settings?tab=operator` 实测渲染出"单轮最大工具步数 / 允许的命令"，
  无页面错误；全量 **1496 passed / 1 failed / 3 skipped**（红仍是 HEAD 就红的 `test_front_i18n`）。
- 待 operator：`systemctl --user restart stackflowos-hub.service`（当前 hub 启动于 17:18，
  代码与配置段都早于本次改动），重启后默认 12 步，可在设置页改。

### 18:54–19:20 对话界面三个问题：400、丢消息、卡死 + 看不到步骤
- 现象（operator 18:54）：①Ctrl+Shift+R 后网页丢一条消息；②助手工作时网页无响应、整个界面不能操作；
  ③更早的 18:58 直接吐 `LLM HTTP 400: Messages with role 'tool' must be a response to a preceding
  message with 'tool_calls'`；④看不到"想了什么/用了什么工具"。
- 400 根因（有日志为证）：`18:57–18:58` 连续 `context trimmed ... 82653 -> 63239 tokens`，
  `trim_messages` 从 index 1 往后删消息时只对"assistant+紧邻一个 tool"特判，多调用组或 orphan 时
  会把 `assistant(tool_calls)` 与它的 `tool` 响应拆开；gateway 于是整请求 400。
  修法两层：`trim_messages` 按**整组**删除（assistant 的全部 tool 响应一起走，orgy 前导 tool 整块丢）；
  新增 `ai/context.py::sanitize_tool_sequence()`，在 `BaseProvider._prepare()` 里对每次请求做最后一道
  清洗（orphan tool 丢弃、无响应的 tool_call 裁掉、尾部悬挂调用删除）。真 gateway 实测：带 orphan tool
  的请求现在返回 "OK" 而不是 400（日志有 `dropped 1 dangling tool message(s)`）。
- 丢消息根因：`_reply()` 里 `streamed_text.endswith(answer)` 分支原本 `return`，
  **跳过了 `_append`** —— 工具步骤的前导话已经把答案流出去时，助手消息从不落盘，刷新就"丢一条"。
  改为只跳过重复 stream、照常持久化。
- 卡死根因：`chat.delta` 每个 token 一次 `setState` → 整个聊天页重渲染（长会话上万节点）。
  与 pi 屏同一个病：`store.ts` 增加 `queueDelta()`（70ms 合并 flush）。
- 看不到步骤：后端一直写 `chat.step`，但前端零监听、且助手消息 `_append` 不带 `meta`。
  现在：`_reply` 把本轮每步（tool/args/state/summary）写进 `meta.tools`（刷新后仍在消息里）；
  `store.ts` 新增 `chatSteps` 切片消费 `chat.step`；聊天页在流式期间用同一套 `ToolCards` 渲染实时步骤，
  收到消息后清空。`MessageView` 早在读 `meta.tools`，这一步只是把数据补上。
- 测试：`tests/test_ai_tool_sequence.py`（10 例：清洗/裁剪成组/Provider 边界）、
  `tests/test_front_chat_steps.py`（4 例：合并、chat.step、meta.tools、流式渲染）、
  `tests/test_chat_agent_loop.py` +1 例（"整段已流出也必须落盘"）。
  全量 **1512 passed / 1 failed / 3 skipped**（红仍是 `test_front_i18n`）。
- 说明：工作树里同时有并行 agent 在改 `operator.max_tool_steps = 0 表示不限制`（config/chat/设置页文案），
  本次提交一并带上（全量测试已覆盖该分支）。

### 19:00–19:20 对话助手接入 reasoning（思考过程，可折叠）
- 诉求（operator）："接 reasoning_content/thinking delta 进 stream，用可折叠的次要样式显示。"
- 事实核查：`ai/providers.py` 里**完全没有** reasoning 处理——DeepSeek 兼容网关在 delta 里发的
  `reasoning_content` 被整段丢掉，非流式的 `message.reasoning_content` 也没有承载字段。
- 改动：
  - `ai/types.py`：`LLMResult.reasoning`（与 `text` 分开，`to_dict()` 带出）。
  - `ai/providers.py`：OpenAI 兼容流式把 `reasoning_content`/`reasoning` 发成
    `{"type":"reasoning"}` delta；非流式解析进 `LLMResult.reasoning`；Anthropic 的
    `thinking_delta`/`thinking` block 同理；reasoning 计入补全 token 估算（网关按 completion 计费）。
  - `session/chat.py`：`_step_stream()` 放行 reasoning delta（以前只放 text）；
    `_reply()` 把它以 `chat.delta` 的 `role="reasoning"` 发出，正文只收 text；
    并把整段思考写进助手消息 `meta.reasoning`（截断 8000 字），刷新后仍在。
  - `store.ts`：`stream.reasoning` 独立字段 + `reasoningPending`（和正文共用 70ms 合并 flush，
    避免又变成每 token 一次渲染）。
  - `MessageView.tsx`：`ThinkingBlock` 用 Astryx `Collapsible` 渲染（默认折叠、次要色、
    maxLines 40），流式与历史消息共用；i18n 中英各两键。
- 验证：真网关（deepseek-flash）流式实测——收到 232 字符 reasoning delta 与 34 字符正文，
  两者互不混淆（`result.reasoning` 232）；端到端测试确认 `chat.delta` 里 reasoning 与
  assistant 两条通道分开、回答正文不含思考内容、`meta.reasoning` 落盘。
  新增 `tests/test_reasoning_stream.py` 6 例；全量 **1518 passed / 1 failed / 3 skipped**
  （红仍是 `test_front_i18n`）。
- 待 operator：重启 hub（provider/chat 是 Python 侧）+ 硬刷（产物已重建，含「思考过程」）。

## 2026-12-17

### 10:15–10:40 团队模式复工：线上状态核查与四条根因

- 线上：`stackflowos-hub.service` active，P-3（StackFlowOS，attached-rw 仓库）状态 review/18%；
  11 个任务：done 2（t-14/t-15）、todo 1（t-23）、blocked 8、doing/review 0；34 个 Agent 全终态；
  15 个单元在线、0 待审批；py 进程 2026-12-04 10:04 启动，之后未重启（未加载后续工作区改动）。
- 用户反馈：主 agents（lead/assistant）与功能 agents（architect/coder/tester/reviewer/researcher/aggregator）
  跑不起来；权限不明确；项目里无法新建会话。
- 已实证根因（非推测）：
  1. **wire-safe 工具名只在原生 tool_calls 路径回译**：`ai/llm.py::LLMBrain._parse` 文本 JSON 路径裸比对
     `payload["tool"]`。隔离 hub 复现 researcher-1 连续 3 次 `未知工具 'project_health'` failed；
     线上 agent-coder-2 是 `未知工具 'shell_exec'`。
  2. **打回/重置 todo 不释放认领**：t-23 被 reviewer 打回 todo 后 assignee 仍是 agent-coder-11；
     随后 coder-12/13/14/15 连续 4 次 `CLAIM_CONFLICT`（0 步 blocked）。隔离 hub 复现同型冲突。
  3. **capability.call 工具在真实 hub 不可用**：worker 侧按 spec.capability="capability.call" 走审批，
     `security/capabilities.get_capability` 抛 `BAD_REQUEST: unknown capability: 'capability.call'`
     （reviewer-5 的 tool.invoked/agent.step 证据，t-17 也记录）。
  4. **pi 屏没有"新会话"按钮**：`usePiSession.newSession()` 与 `pi.action.new_session` 键都在，
     header 未渲染；实测后端 `POST /api/pi/command {"type":"new_session"}` 正常（返回新 sessionId、
     messageCount=0、thread=[]，旧 .jsonl 保留）。这也是 test_front_i18n 唯一红项（pi 17 键未用）。
- 权限不明确的具体表象：Agent 对话/派工/项目页都不展示角色工具、审批默认值、生效规则与工作区读写模式；
  审批规则只能在审批页最下方看到且 scope 被截断；attached-ro 的"写/shell 会被拒"没有在项目页讲清。
- 团队模式（DSH Agent Teams）建立 4 个并行任务，写域互斥：
  - task-1 `agent-runtime`：工具名回译、capability.call 审批桥、角色提示词（含 t-23 R1-R4、lead 重试语义）。
  - task-2 `orchestration`：打回/重置 todo 释放认领、脏 todo 接管、终态清理、lead 重拉与重派。
  - task-3 `pi-sessions`：新会话按钮 + 消费 17 个未用 i18n 键 + 回归（修 i18n 基线红项）。
  - task-4 `permissions`：`GET /api/permissions` 只读视图 + Agent 对话/派工/项目详情的权限可见性。
- Lead 保留：线上清理与重启、webassets 构建、全量测试、隔离 hub 端到端真实 LLM 验证、文档/提交。

### 10:40–10:56 四个工作流并行交付、集成与门禁

- **task-1 agent-runtime（bed1b7a）**：`LLMBrain` 原生/文本 JSON 共用 `_resolve_tool_name` 回译
  wire-safe 名；`get_tool` 执行入口兼容两种写法；`agent_chat`/系统助手文本 JSON 路径同步回译；
  `capability.call` 注册为 low 风险元能力（hub 侧 `ensure_approved` 对目标能力不变）；
  coder/tester/lead 提示词补齐点号工具名、shell 单命令契约与 blocked 重派流程；t-23 决策文档
  改为"已按方案 B 实施，待评审"，删除过期 patch；docs/architecture §6.1/§8.4 同步。
- **task-2 orchestration（81f4f0e）**：`task_claim` 对 todo 一律可接管旧 assignee、doing 不可抢占；
  `task_update` 进/回 todo 自动清 assignee/started_at/finished_at/error（显式字段优先）；
  runner 对 blocked 重派先回 todo、doing 校验归属、killed 释放任务；app/supervisor 启动回收过期
  roster（STALE_ROSTER）并释放其 doing/review 任务；修复重启后 allocator 从 0 复用历史 unit_id
  导致 lead 被旧记录复用的 bug（`_fresh_work_id` + register 不复活终态行 + lead 注册清 degraded）；
  README 补「任务认领与重派」「主管重拉」。
- **task-3 pi-sessions（df51c24）**：pi 项目页新增「新会话」「停止本轮」按钮；newSession 用
  sessionEpoch + 事件游标排空防旧会话回灌；17 个未用 i18n 键全部真实落地（nav.pi/app.sub.pi 迁
  extra.ts），pi 字典 62 键 0 未用，基线 i18n 红项转绿；新增 test_front_pi_session 9 例、
  pi_agent 2 例、event-window 1 例。
- **task-4 permissions（445b1f3）**：新增只读 `stackflowos/permission_view.py` +
  `GET /api/permissions?project_id=&agent_id=`（角色/工具矩阵、安全默认值、能力默认结果、
  规则相关性、待审批、单 agent 最近拒绝/审批事件；viewer 可读、无 secrets/preview）；
  Agent 对话侧栏「权限」卡、派工弹窗角色权限摘要、项目详情「Agent 权限」区块；
  i18n 仅写入 agents.ts/projects.ts；test_web_permissions 15 例、test_front_permissions 15 例。
  - 关键事实：attached-ro 的写/删/shell 拒绝发生在 `ToolExecutor._prepare`（早于策略与审批），
    UI/API 明确展示为"直接拒绝、不进入审批"；`allow_shell=false` 同样是执行器硬拦截。
- **集成验证**：全量 `python3 -m pytest -q tests` → **1626 passed, 3 skipped, 755 subtests**
  （基线 1540 passed / 1 failed / 3 skipped）；`scripts/build_webui.sh` 退出 0；`webui npm test`
  4 passed；`test_web_assets/test_front_i18n/test_front_permissions/test_front_pi_session` 42 passed。
- Lead 补充：README 权限小节增加「权限在哪看」与 capability.call 行；docs/architecture §7 改为
  todo 可接管旧 assignee 的认领语义；`.gitignore` 忽略 `.artifacts/`。

### 11:00–11:28 真实 LLM 端到端验证与二次根因（native args 包装）

- 第一次隔离 hub E2E（真 LLM、8 条项目规则、7 个计划任务 + 1 个校验任务）：
  - 成功：researcher/architect/coder-2 完成，审查/权限/认领释放/pi new_session/操作员对话检查通过；
    `unknown_tool_events=0`、`CLAIM_CONFLICT=0`、`unknown_capability=0`。
  - **新根因**：lead 反复 `TOOL_LOOP`（连续 6 次 `argument 'task_id' is required (agent has no task)`）。
    读 agent-context.db 原始 tool_calls 发现模型在 native 调用里把参数又包了一层：
    `task_update` args=`{"args":{"task_id":"t-4","patch":{...}}}`；同一轮 `fs_list` 的
    `{"args":{"path":"artifacts"}}` 静默列了根目录、`wait` 的 `{"args":{"seconds":60}}`
    退回默认 5s——根因是 native 模式系统提示仍整段附带 legacy `{"tool","args"}` 协议，
    而三个 native 调用点没有解包容错。coder-1 则真跑满 max_steps=64 后 blocked。
- task-5 `agent-runtime`（15da408）：`ai/types.py::normalize_native_arguments` 解包单/多层
  `args`/`arguments` 包装（capability.call 自有 args 不误拆）；接入 `LLMBrain._parse_tool_call`、
  `agent_chat` native 分支、`chat.py` native plan；native/legacy 提示词分流（native 明确扁平参数、
  不带 tool 字段、仅无法原生时退回 JSON）；`capability.call` 描述禁止调内置工具；
  `_task_id_arg` 报错给出 `{"task_id":"t-4"}` 示例。新增 `tests/test_native_arguments.py`（75 subtests）。
- 第二次隔离 hub E2E（修复后，真 LLM）：**7/7 任务全部 done，进度 100%，15 个 Agent 全 done**
  （lead/researcher/2 architect/2 coder/tester/7 reviewer/2 aggregator），failed/blocked=0；
  unknown_tool / CLAIM_CONFLICT / unknown_capability 均为 0；仅 1 次人工审批（含反引号的 python3 -c 探测）；
  permissions/claim_release/pi_new_session/operator_chat 四项检查全绿。全量 pytest 1648 passed / 3 skipped。
- task-6 `permissions`（续）：项目详情能力列表改为「默认结果 + 规则覆盖」——有放行规则显示
  「有 N 条放行规则 / 已由 N 条规则放行」、有拒绝规则显示「有 N 条拒绝规则」，hint 说明默认=未命中规则、
  规则按主体/范围匹配；Agent 侧栏权限卡与派工弹窗补「本项目规则 N 条」说明（不再把 p-3 有 13 条
  规则放行的 fs.write/agent.spawn 一律标"需人工审批"）；test_front_permissions 18 例、
  test_web_permissions 16 例。
- task-3/7 `pi-sessions`（续）：① 首次打开 pi 页进程卡"尚未启动"竞态修复（先 state 后 status），
  补 test_front_pi_session 1 例；② 空新会话跨重启丢失：新增 `active-session.json` marker，
  new_session/switch/fork/clone 成功后原子写活动 sessionId，spawn 优先 `--session-id` 续接空会话，
  marker 损坏/会话失效回退原先"最新非空 .jsonl"逻辑；test_pi_agent 16→26 例；真实 pi 1.7 probe 通过。
  用户实测"新建会话后重启又显示旧 872 条"问题解决（验证见下）。
- **live 状态清理（p-3）**：重启 hub 加载新代码；aggregator-106 自动运行并更新 brief；按证据复核
  关闭 t-16/t-18/t-19/t-21/t-22/t-23（done，附操作员备注），t-13/t-17/t-20 保留 blocked 并备注
  （可 task.update status=todo 重派 / 可由操作员决定关闭）；p-3 现为 done 8 / blocked 3 / 进度 73%。

### 11:30–13:50 线上真实验证：新会话跨重启持久 + 主/功能 Agent 自主闭环 13/13

- **部署**：`systemctl --user restart stackflowos-hub.service` 加载全部修复（HEAD 00ab433/13a22a1 等）；
  `/healthz` 200，状态无损；重启时 `reconcile_stale_agents` 无遗留非终态行（历史终态保留）。
- **pi 新会话跨重启（task-7）实测**：打开 `#/pi/p-3` 首屏即显示真实 PID（不再"尚未启动"）；
  点击「新会话」→ marker 写入新 sessionId `01a2820e-...`、消息数 0；重启 hub 后再打开，
  仍为该空会话（journal: `resumed_from=...01a2820e....jsonl`），旧 872 条会话完好保留在磁盘，
  不再被错误续回。
- **权限可见性实测**：项目详情「Agent 权限」显示 13 条生效规则与「能力默认结果与规则覆盖」
  （shell.exec 6 条放行规则、fs.write/agent.spawn/data.write/project.update 各 1 条；net.fetch/
  project.archive/fs.delete/agent.kill/project.delete 仍默认需审批）；Agent 对话侧栏规则说明、
  派工弹窗角色摘要与项目规则数均正常渲染。
- **线上主/功能 Agent 真实闭环**（操作员重置 t-13 → `POST /api/agents {role:lead, project_id:p-3, task_id:t-13}`）：
  - 新 lead `agent-lead-3` 拿到新 unit `lead.2`（未复用历史 lead.1/lead.3），claim t-13；
  - lead 自主重置/重派 t-17→reviewer-8/9、创建 t-24（coder-16 跑 pytest 落盘证据）、
    t-20 改口径给 coder-17+reviewer-10、创建 t-25 全量回归给 tester-6；
  - tester-6 独立运行 `python3 -m pytest -q tests`（HEAD 00ab433）→ **1661 passed, 3 skipped,
    830 subtests, exit 0**，落盘 `review/t-25-full-regression.md`；
  - reviewer 多轮复核后 t-13 于第五轮由 reviewer-13 放行，lead-4 收尾；p-3 最终
    **13/13 done、进度 100%、0 blocked**（45 个 Agent 历史记录，活跃 0）。
  - 过程中 lead 曾创建 t-24 让 coder 跑 `tests/test_ai_tool_sequence.py`（10 passed）补运行证据，
    reviewer 因无 shell 不能自己跑 pytest 而打回/放行，属角色权限边界（已如实写入 review 产物）。
- **线上 agent 自发现的新 bug（已修，未及在本次重启前生效）**：`event.query` 的
  `since_ts/until_ts` 被模型填 0 时，工具把 `until_ts=0` 透传给 `EventLog.query`（语义为
  ts<=0），导致历史查询恒空，reviewer/lead 的 brief 连续记录"event.query 无法回查本项目历史事件"。
  已修：`agents/tools.py::_event_query` 把非正时间戳视为未设置；`tests/test_agent_tools.py`
  新增 `test_event_query_ignores_zero_timestamp_filters`（正数边界仍透传）。
- **提交**：agent 产物（review/t-13…t-25 等）与本轮修复一并提交；`logs/codex/*` 属 .gitignore 运行日志。
- **残余**：① reviewer 无 `shell.exec`，需要运行证据的任务仍依赖 tester/human（t-17/t-13 最终以
  单测+全量回归+静态核对为口径，真实带 tool 的 LLM chat 请求未在线上发起）；② t-20 的 codex
  本机不可用，lead 已改验收为 E1–E5 覆盖核对；③ autonomy 对 t-23 的 retry budget 已耗尽（5 次），
  由人工/lead 重置后才会再派；④ 旧 agent 历史记录（blocked/dead）保留，不占活跃槽位。

### 14:00–14:35 网页“会话”体验复验与修复：思考展示 / 输入框 / 卡顿

用户反馈会话仍有 3 类问题：思考内容展示混乱、输入框错位和不完善、工作时卡死无响应。
用 Playwright 在隔离 hub（复制线上 200 条对话/80 条快照，真实 LLM）逐项复现并修复：

1. **思考内容展示混乱**
   - 长 reasoning 的折叠行里预览文字抢占宽度，把“思考过程”挤成竖排两行、字数挤成
     “（6477 字，”+“点开看）”（实测标签宽 34px、高 29px）；展开后提示仍写“点开看”。
   - 流式时先渲染工具卡再渲染思考块，落盘后 MessageView 却是思考→工具→正文，整块位置跳变。
   - pi 屏把思考塞进正文气泡里（`maxLines={6}` 截断、与答案紧贴），也难区分。
   - 修：`.sfo-thinking-trigger/.sfo-thinking-label/.sfo-thinking-preview` 固定标签不换行不收缩、
     预览 `flex:1; min-width:0` 省略号；展开态提示改“（N 字，收起）”；MessageView/StreamView/pi
     统一“思考→工具→答案”；pi 换用同一折叠思考块（`PiThinking`，`pi.thinking.chars*`）。
2. **输入框错位与不完善**
   - Agent 对话与 pi 屏在 <1180px 时仍保留 340px 右侧面板，900px 下会话列只剩 300px、输入框
     276px（实测），文字被压扁；主对话早已隐藏 WorkPanel，其余两屏没有。
   - 主对话缺“停止”按钮：`ChatComposer` 没传 `onStop/isStopShown`；忙时仍可再次发送，
     后端也无单轮限制——二次发送会开第二个 `_reply`，两路 delta 混进同一个流气泡；
     忙时按 Enter 还会清空刚输入的文字。
   - 修：Agent/pi 与主对话统一 `useMediaQuery('(min-width: 1180px)')`，窄屏隐藏右栏
     （900px 下输入框恢复 616px，1280/1024/900/760/390 全宽度实测无横向溢出）；
     `ChatService.busy()/cancel()` + `POST /api/chat/cancel` + `GET /api/chat` 返回 busy；
     主对话加停止按钮、忙时占位提示、单轮 409 防重入、重新加载后续接 busy、忙时 Enter
     保留草稿；Agent 对话同样保留草稿。取消时 `_reply` 落盘“部分正文+（已停止本轮回复）”
     并保留工具/思考 meta，app 关停时不写这条（`_closed` 保护）。
3. **卡死/无响应**
   - 主对话每条消息的 `MessageView` 未 memo，每个 70ms 流式 flush 会重渲染全部 80 条历史
     （含 6000–8000 字思考、60–70 个工具卡）的 Markdown；同时每个 `chat.delta` 还重建/排序
     300 条 events 数组并触发 WorkPanel 重渲染。
   - 首屏一次挂载 80 条消息（19,303 DOM 节点）：长任务 371ms、最大帧间隔 383ms。
   - 修：`MessageView` 改 `memo`；`chat.delta/chat.typing` 不再写入 `events`（只推进 lastSeq，
     流/typing 直接入 store，pi/agent 事件路径不受影响）；历史按 30 条窗口渲染，顶部“显示更早”
     + 滚到顶自动加载。
   - 实测（同一隔离数据、真实 LLM 多工具回合）：流式期间长任务 **0**、最大帧间隔 **17ms**
     （修复前 207ms / 200ms）；首屏 30 条、9,295 DOM 节点，长任务 172+210ms、最大帧间隔 200ms
     （修复前 371ms / 383ms）。窗口首屏 30 条，点击“显示更早”/滚顶可加载全部 80 条。
   - 忙时输入保留：忙时输入并 Enter 后文章数不变、输入框文字保留；点停止后流清空、
     落盘“（已停止本轮回复）”，随后可继续发送；流式中刷新页面仍显示停止按钮（busy 从
     GET /api/chat 恢复）并可停止。
4. **测试**：`tests/test_chat_cancel.py`（3 例：忙时 409、取消保留部分答案并可继续、关停不写停止消息）、
   `tests/test_web.py` 增 busy/cancel 路由契约、`tests/test_front_chat_ui.py`（思考布局/顺序/
   memo/事件流/停止/响应式/窗口/草稿保留/pi 折叠思考）。全量：**1679 passed / 3 skipped /
   832 subtests / 0 failed**。
5. **Agent 对话同样加固**：`ChatView` 的 `MessageRow` 改 `memo`；`useAgentChat` 把
   `agent.chat.delta` 按 60ms 批量折叠（终态/assistant 消息立即 flush，pending 上限 240），
   不再每个 delta 重渲染整屏；WorkPanel 改选“非 ephemeral 最近 12 条”稳定切片（过滤
   `pi.delta/pi.thinking.delta/pi.tool.delta`），后台 Agent/pi 流式时不再拖着工作台重渲染。
   隔离实测 Agent 对话多工具回合：长任务 0、最大帧间隔 17ms（无控制台错误）。

### 15:10–15:32 主对话多话题（多线程会话）

用户：“那增加这个功能，让我能开启多个话题会话”。按方案 A 落地：

- **数据模型**：`ChatThread`（id/title/title_auto/created_at/updated_at/archived/
  messages/summary/usage/compacting）；`ChatService._threads` + 持久化 `_active_thread_id`；
  `chat.json` 升级 v2（`threads` + `active_thread_id`，顶层继续镜像当前话题的
  `messages`/`summary` 兼容旧读取与测试）；旧单线程文件迁移成固定标题「历史对话」，
  200 条消息与摘要原样保留。
- **并发与隔离**：`_tasks: thread_id → Task`，每话题同时一轮、不同话题可并行；
  工具步骤/用量改走 `ContextVar(TurnState)`，`_prompt_history`/`_maybe_compact`/
  `_emit_step` 默认取当前任务话题；`chat.message`/`chat.delta`/`chat.step`/
  `chat.compacted` 都带 `thread_id`，另发 `chat.threads` 同步列表/当前话题。
- **CRUD/规则**：新建（首条用户消息自动生成 ≤28 字标题，重命名后不覆盖）、切换
  （激活持久化）、重命名（空标题 400）、归档（只读，发送 409；可恢复）、删除（忙时
  409；删除/归档当前话题自动切到最近非归档，没有则新建空话题）；`busy(thread)` /
  `cancel(thread)` 按话题；停止/取消只作用于该话题并落盘部分正文 +「（已停止本轮回复）」。
- **REST**：`GET/POST /api/chat/threads`、`POST /api/chat/threads/{id}/activate`、
  `PATCH/DELETE /api/chat/threads/{id}`；`/api/chat` 支持 `thread_id` 并返回
  `thread/busy/thread_id`；`/api/state` 增 `chat_threads`、`chat_active_thread_id`。
- **前端**：`store` 增 `chatThreads`/`chatActiveThreadId`；`chat.threads` 事件更新列表，
  其它话题切换时清空旧记录、丢弃 pending delta、拉快照替换（不 merge）；event 按
  `thread_id` 过滤，后台话题的 delta/step/message 不进入当前气泡。Chat 屏头部加话题
  DropdownMenu（列表/当前标记/已归档区 + 新话题/重命名/归档/恢复/删除）与「新话题」
  按钮；重命名 Dialog、删除 AlertDialog；归档话题输入区换成只读 Banner +「恢复话题」；
  草稿按话题保存；`activeThread.busy` + `getChat(thread_id)` 使切到忙碌话题时可继续停止。
- **测试**：`tests/test_chat_threads.py`（8 例：旧文件迁移、自动标题、归档只读/恢复、
  删除与忙时保护、双话题并行且互不串上下文/事件、重启持久化用量/标题/当前话题、
  HTTP 全流程 201/202/200/404）；`tests/test_front_chat_threads.py`（前端 store/API/
  菜单/对话框/草稿/双语键 7 组）；旧 chat/compaction/cancel/web 测试全部保持通过。
- **浏览器 E2E（隔离 hub + 真实 LLM，复制线上 200 条历史）**：迁移后「历史对话 200 条」→
  新话题空态→发送后自动标题「话题甲第一条消息…」→切换/草稿保留→第二话题多工具回合
  运行中切走（历史话题不被写入）→后台完成后切回结果完整→重命名「运行环境排查」→
  归档（自动切话题、只读 Banner、无输入框）→切到已归档→恢复→删除（确认框后自动切换）
  →刷新后当前话题/列表保持；控制台 0 错误。截图 `/tmp/topics-*.png`。
  另测：多工具回合运行中切走，菜单显示「回复中」；切回忙碌话题时显示停止按钮，
  点停止后落盘部分正文 +「（已停止本轮回复）」，可继续发送。
- **全量**：1694 passed / 3 skipped / 851 subtests / 0 failed（`/tmp/sfo-full-pytest7.log`）。

### 16:26–17:10 全量审计（4 路并行：运行态 / 代码 / 质量门禁 / 文档）

操作员问「当前 StackFlowOS 还有什么问题吗」。4 路子代理只读审计，未改文件、未重启 hub：

- **运行态**：hub 健康、15 单元 online、0 pending/lease；发现 2 个高危——① 凭据明文落进
  events/chat/pi/备份（events.jsonl 含 api_key、SFO_WEB_TOKEN、operator 长期 token；
  chat.json 含 token；pi jsonl 含 api_key；根因 pi bridge/chat 事件未 redact）；
  ② shell 放行规则可绕过（`python3 -c`、`cat` 工作区外文件、`sed -i` 均 allow high，
  `path_prefix` 只校验 cwd，`sandbox=off`，worker 同 uid）。中危：正常退出 worker 留
  zombie + 日志 fd（aggregator.4 PID 53972 已 1.5h）、审批超时静默（0 通知 sink）、
  p-3 健康检查永久 not_ready（且 scaffold 建议会弄脏 attached-rw 仓库）、备份 23 天未
  更新且缺 `agent-context.db`/`pi/`、主对话刷新只显示 80/200 条、tmp 464MB、45 个历史
  Agent 不清理、pi 生命周期/备份缺口、patrol 事件刷屏（33k 条占 57%）。
- **代码审查**：复现 H1 初始加载竞态（SSE backlog 把后台话题 delta 当当前话题，UI 永久
  busy）、归档全部话题落回已归档、>4000 字用户消息在 prompt 重复、权限视图漏计通配
  规则与常驻规则 scope 未脱敏、chat.json 坏文件/坏行阻止启动、event.query 0 时间戳
  返回最旧 N 条、operator shell 取消不杀子进程、unit.allocate 复用历史 id、v2 chat.json
  2.5MB 写放大等。
- **质量门禁**：独立复跑全量 1694 passed / 3 skipped / 851 subtests；前端 tsc/build 绿；
  `/tmp` 隔离重建 73 个产物与已提交 webassets sha256 完全一致；但前端测试多为源码字符串
  断言（假绿）、`.venv` 缺 pynng、无 lint/CI、分支领先 origin 17 commits。
- **文档**：known-limitations 基线落后 47 commits；README 写「助手不能碰宿主 shell」与
  实现相反、8 屏缺 pi；architecture/operations 多处过期（TLS、步数、`agent-context.db`
  路径、`--include-projects`）；deploy unit 与线上漂移。

### 17:10–18:25 修复（用户指示：除 凭据 与 shell 放行规则 外全部修）

4 路并行实现（chat-core / runtime-ops / frontend / docs），lead 集成、回归、重建资产、部署：

- **对话核心（chat-core）**：归档全归档→自动新建可写空话题；`MAX_THREADS=100`（create
  硬上限、兜底软上限）；chat.json v2 去掉顶层 `messages`/`summary` 镜像 + 紧凑 JSON +
  `meta.tools.args` 截断（2,526,545 → **974,877 bytes**，-61%；旧 v1 与带镜像旧 v2 可
  迁移）；坏 JSON 隔离 `chat.json.corrupt-<ts>`、坏 thread/消息行跳过；>4000 字当前用户
  消息只注入一次完整原文；自动标题严格 ≤28 字（含省略号）；权限视图通配规则计入每行、
  `_annotate_rule` 返回 scope 脱敏（匹配仍用 raw）。
- **运行态/编排（runtime-ops）**：`reap_exited()` + monitor 周期回收（timeout=0 也运行）
  解决 zombie/fd；`run_shell` CancelledError 杀进程组；`unit.allocate` 用 `fresh_work_id`；
  `prune_finished(keep_days=7)` 清理旧终态 roster 并持久化 `retired_unit_ids` 防 unit_id
  复用；agent 与 operator 的 `event.query` 缺省/0 边界返回最近 N 条；attached/external
  缺骨架改 WARN 且不再建议 scaffold；`agents.active` 只算阻塞开放任务的 blocked；
  `storage.tmp_keep_days=7` 启动清理过期 tmp；备份纳入 `agent-context.db(-wal|-shm)` 与
  `pi`，新增 `deploy/stackflowos-backup.service/.timer`；`on_project_closed` 扩展钩子停 pi；
  `/api/approvals` 返回 `timeouts`；`notify_events` 默认改为真实事件
  `approval.requested/expired/timeout + failure.detected + agent.failed + sys.booted/shutdown`；
  `deploy/stackflowos.service` 与线上 unit 指令同步；CLI scaffold 对 external 项目 stderr 警告。
- **前端（frontend）**：`bootStore` 先等 `/api/state` 再连 SSE；`!loaded` 丢弃 `chat.*`、
  `forActive` 要求 thread 匹配、首次快照/切换替换 chat 并清 stream/typing/steps；
  Chat 屏用 `GET /api/chat?limit=200` 拉全量历史并按 id merge（200 条可逐页查看）；
  WorkPanel 过滤 patrol/lease.renewed，Events 屏默认隐藏巡检心跳（Switch 可显示）；
  `approval.timeout` 入库 + error toast，审批屏顶部可折叠/可关闭超时横幅；
  删 `Placeholder.tsx`、`shell.run` 示例改 `shell.exec`；新增 `webui/tests/store-behavior.test.mjs`
  （esbuild 真跑 store，9 例）并接入 `npm test`。
- **文档（docs）**：11 个文档刷新——README（shell 事实、9 屏含 pi、5 tab、规则位置、多话题
  边界、超时/巡检/备份/清理/配置）；known-limitations 重写为 16 条（含 operator shell、pi
  Posture A、多话题、attached-rw、权限视图、autonomy/roster、备份覆盖；如实记录凭据/shell
  规则暂不收紧）；architecture RPC/API/事件/扩展/模块/测试/配置全面更新；operations 路径/
  备份/timer/`--include-projects` 修正；onboarding、team/{pi,front,ops,dist}、deploy/README、
  webui/README 对齐。
- **lead 侧**：修 `.venv`（补装 pynng/pytest-subtests）；`scripts/test-report.sh` 解释器顺序
  （`SFO_PYTHON` → `.venv` → `/tmp/sfo-venv` → `python3`）；`tests/conftest.py` 成功会话
  自动清理本次新建 scratch（并发 pytest 时跳过），`tests/test_test_infra.py` 增单测。

### 18:25–18:35 回归、部署与清理

- **全量回归**：`.venv/bin/python` 下 `scripts/test-report.sh` →
  **1752 passed / 2 skipped / 864 subtests / 125.80s / exit 0**（2 skip：mDNS 环境、
  pyzmq 未装；报告 `.stackflowos/test-report/{pytest.log,junit.xml}`；conftest 清理 393 个
  scratch 路径）。前端 `npm test` **13 passed**、`typecheck`/`build` 通过；
  `scripts/build_webui.sh` 重建 `stackflowos/webassets`。
- **备份与 timer**：安装 `deploy/stackflowos-backup.{service,timer}` 到 `~/.config/systemd/user`，
  `enable --now`；17:44 重启前备份 6.5MB、18:23 重启后备份 6.2MB（manifest 含
  `agent-context.db(-wal|-shm)`/`pi`，`run/tmp/logs/backups` 0 项）；下次 03:35。
- **部署**：17:46:48 `systemctl --user restart stackflowos-hub.service`（PID 261849），
  `/healthz` 200；启动日志 `pruned 242 stale tmp entries`，无 ERROR。
- **线上验收**：chat.json 974,877B（keys 仅 version/active_thread_id/threads，200 条保留）；
  agents 45→16、`retired_unit_ids` 29；`.stackflowos/tmp` 464M/300 项 → 0 项
  （启动清 242 + 手工清 58 今日测试残留），`.stackflowos` 526M→67M；p-3 健康检查
  `ready=true`（0 fail/4 warn/8 ok）；dry-run 巡检 findings 1→0（headline 系统正常）；
  `/api/approvals` 含 `timeouts`；旧 zombie PID 53972 随重启消失，新 hub 无 defunct。
- **浏览器 E2E（live）**：经 `sfo url` 登录；对话可加载 200 条（最早一条「删除了吗？」可见、
  「显示更早」消失）；现场面板显示 sys/unit 实质事件（无 patrol）；事件页默认 0 条
  `autonomy.patrol`、开关后出现；项目页无「项阻断」；agents 16；approvals/units/autonomy/
  settings 全部 0 console error；截图 `/tmp/live-after-*.png`。
- **分支**：按阶段本地提交并推送 `feat/chat-rolling-summary` 到 origin（不直接合并 main；
  PR/合并由操作员决定）。审计处置对照与未处理项见 `review/2026-12-17-audit-fixes.md`。
