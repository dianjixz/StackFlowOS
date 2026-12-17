# 2026-12-17 全量审计与修复验收记录

- 日期：2026-12-17（审计 16:26–17:10；修复 17:10–18:30）
- 修复前基线：`feat/chat-rolling-summary @ 364135b`，运行中 hub PID 37192（15:28 启动）
- 修复范围：用户指示「除 凭据 和 shell 放行规则 部分，其他都修复」
- 修复后验证：全量 pytest **1752 passed, 2 skipped, 864 subtests passed in 125.80s，exit 0**
  （`.venv/bin/python`；报告 `.stackflowos/test-report/pytest.log` + `junit.xml`）；
  前端 `npm test` **13 passed**、`npm run typecheck` / `npm run build` 通过；
  控制台资产已重建到 `stackflowos/webassets`。
- 部署：`systemctl --user restart stackflowos-hub.service`（17:46:48，PID 261849），
  `/healthz` 200；备份 timer 已启用并完成两次备份（17:44 / 18:23）。

## 1. 审计发现与处置对照

| # | 审计发现（修复前） | 处置 | 验证证据 |
|---|--------------------|------|----------|
| 1 | 后台话题 SSE backlog 在初始加载时泄漏进当前话题并卡死 busy | 前端 `bootStore` 先快照后 SSE；`!loaded` 丢弃 `chat.*`；`forActive` 要求 thread 匹配；首次快照/切换强制替换并清流 | `webui/tests/store-behavior.test.mjs` 9 例；live E2E 0 console error |
| 2 | 归档活跃话题且其余全归档时 active 落到已归档话题 | `_pick_active_thread` 只选非归档；`_choose_active_after` 无候选时新建空话题 | `tests/test_chat_threads.py` 全归档→新可写话题 |
| 3 | 刷新后 200 条历史仅显示最近 80 条 | Chat 屏挂载/切话题时 `GET /api/chat?limit=200`；`applyChatHistory` 按 id 合并且拒绝过期响应 | live E2E：点击「显示更早」后最早一条「删除了吗？」可见 |
| 4 | chat.json 2.5MB（顶层镜像 + 写放大 + 原始 args） | v2 仅存 `version/active_thread_id/threads`、紧凑 JSON、`meta.tools.args` 复用 `_short_args`；新增 `MAX_THREADS=100`（create 硬上限，兜底软上限） | live `chat.json` 2,526,545 → **974,877 bytes**（-61%），200 条消息/摘要完整；v1 与带镜像旧 v2 可迁移 |
| 5 | >4000 字用户消息在 prompt 中重复一次 | 当前用户轮复用 prompt 槽位并替换为完整原文，只注入一次 | `test_chat_context.py` 5000 字输入仅 1 条且完整 |
| 6 | 停止按钮不终止 operator shell 子进程 | `run_shell` 捕获 `CancelledError` → `_kill_group` 后传播；`finally` 清理 pumps/proc | `test_operator_shell.py::OperatorShellCancelTests` 取消后 `sleep`/shell 均消失 |
| 7 | 正常退出 worker 留 zombie + 日志 fd 泄漏 | `AgentSupervisor.reap_exited()` + monitor 每周期回收（timeout 关闭时也运行）；`_close_log` | `test_supervisor.py`；live 重启后旧 PID 53972 消失、新 hub 无 defunct |
| 8 | 权限视图漏计 `capability="*"` 规则；常驻规则 scope 未脱敏 | `_capability_matrix` 单独累计通配 allow/deny；`_annotate_rule` 对返回 scope 脱敏（匹配仍用 raw） | `test_web_permissions.py` 通配计数与审批中/always 规则均不含密钥 |
| 9 | v2 chat.json 坏 JSON/坏 thread 行阻止 hub 启动 | 坏文件隔离为 `chat.json.corrupt-<ts>` 并新话题启动；坏 thread/消息行跳过、int 安全兜底 | `test_chat_threads.py` 截断文件/坏行/重复 id/坏时间戳 |
| 10 | `event.query` 0 时间戳修复不完整，返回最旧 N 条 | agent 工具与 operator 工具统一：缺省/0 且无正时间边界时返回**最近** N 条（oldest-first），`since>0` 增量；支持 types/source/agent/time 过滤 | `test_agent_tools.py`、`test_operator.py`、`test_runtime_ops.py`（且保留 `since=3` 旧语义） |
| 11 | autonomy patrol 每 120s 事件淹没现场/事件页 | WorkPanel 过滤 `autonomy.patrol.*` 与 `lease.renewed`；Events 屏默认隐藏巡检心跳（可开关，含空态与显示按钮） | live E2E：默认 0 条 patrol 可见、开关后出现；现场面板显示 `sys.*`/`unit.*` 实质事件 |
| 12 | p-3 健康检查永久 1 fail，autonomy 持续告警；scaffold 建议会污染仓库 | attached/external 缺骨架改 WARN 且不再建议 `sfo project scaffold`；`agents.active` 只算阻塞开放任务的 blocked；历史终态 Agent 按 `roster_retention_days=7` 清理并持久化 `retired_unit_ids` | live：p-3 `ready=true`（0 fail / 4 warn / 8 ok）；dry-run 巡检 findings 1→0；agents 45→16（15 done / 1 历史 blocked）；`retired_unit_ids=29` |
| 13 | 审批超时静默（通知 0 sink） | `GET /api/approvals` 返回 `timeouts`；`approval.timeout` 默认进 `notify_events`；前端超时 Toast + 审批屏可折叠/可关闭横幅；`notify_events` 去掉无发射点的 `approval.created`/`unit.failed`，改为真实事件 `approval.requested`/`failure.detected`/`agent.failed` 等 | `test_runtime_ops.py`、`test_ops_notifications.py`；live `/api/approvals` 含 `timeouts`；store 行为测试覆盖 timeout 事件/去重/关闭 |
| 14 | 备份 23 天未更新且缺 `agent-context.db`/`pi/` | `_INCLUDE_ENTRIES` 增加 `agent-context.db(-wal|-shm)` 与 `pi`；新增 `deploy/stackflowos-backup.service/.timer`（每日 03:30、Persistent）；`deploy/stackflowos.service` 与线上 unit 指令同步 | live 定时器已启用（下次 2026-12-18 03:35）；18:23 备份 6.2MB，manifest `includes` 含上述项，`run/tmp/logs/backups` 0 项 |
| 15 | `.stackflowos/tmp` 464MB 无清理；test 残留污染 live state dir | 启动按 `storage.tmp_keep_days=7` 清理过期顶层项；`tests/conftest.py` 成功会话清理本次新建 scratch（并发 pytest 时跳过） | live：启动剪掉 242 项 + 手工清理 58 项今日测试残留 → `.stackflowos/tmp` 0 项；`.stackflowos` 526M → **67M**；全量跑自动清理 393 项 |
| 16 | pi 归档/删除/完成不停进程；pi 未入备份 | 扩展契约新增 `on_project_closed(project_id, reason)`；`PiExtension` 停对应 RPC 进程；`archive/delete/complete` 接入；`pi/` 进备份 | `test_pi_agent.py` 真实 PiExtension 全链路 |
| 17 | 文档与实现矛盾/过期（README shell、8→9 屏、pi 缺席、known-limitations 落后 47 commits、operations 路径等） | README/known-limitations/architecture/operations/onboarding/team/deploy/webui 共 11 个文档刷新；`known-limitations` 重写为 16 条并如实登记凭据/shell 规则现状 | 文档自检：JSON 示例可解析、链接/围栏/`路径::符号` 校验 0 缺失；9 屏/5 tab/配置默认值核对 |
| 18 | `.venv` 缺 pynng；`test-report.sh` 解释器顺序过期；`unit.allocate` 复用历史 id；operator `event.query`；`notify_events` 失效事件名；Placeholder 死代码；`shell.run` 示例；自动标题 29 字；deploy 漂移 | 修复 `.venv` 依赖与 `test-report.sh` 顺序；`fresh_work_id`/`retired_unit_ids`；operator event.query；notify 默认值；删 Placeholder、改 shell.exec 示例、标题严格 ≤28；同步 deploy unit | 各自单测通过；`test_aggregation.py`、`test_runtime_ops.py`、`test_front_i18n.py`、`test_web_assets.py` |

## 2. 明确未处理（按用户要求排除或保留）

- **凭据部分**：未轮换 LLM key / `SFO_WEB_TOKEN` / operator 长期 token；未给 events/chat/pi 输出补 `redact_text`；未收紧 `.stackflowos` 文件权限；历史泄露记录与 tmp 副本未清理（tmp 仅清测试 scratch）。`/api/rules` 与 events 的凭据现状仍在。
- **shell 放行规则/sandbox**：未收紧 `rule-6577e3d3d7` 等允许 `python3 -c`/`cat` 任意路径的规则，未启用 Landlock/bwrap，未改 `operator.shell_commands`/`max_tool_steps`；启动时 `rule-9ebb143136` 的 legacy 告警仍会出现；`operator` 工具模型仍会看到原始 stdout。
- **功能路线**：pi 仍是 Posture A（只审计、不进审批）；pi 配置无 UI；未建 CI/ruff/mypy；未合并 `main`。

## 3. 遗留风险/备注

- 话题上限为软上限：`create_thread` 硬上限 100，但「全部归档→自动兜底空话题」不受限（代码/文档已如实说明）。
- `chat.json` 迁移后旧 `usage` 未保留，`/api/state.context` 仍显示「未提供」，直到下一轮真实回复写入 provider 用量（v1 未持久化 usage，属既有数据边界）。
- `agent-context.db` 备份为文件级拷贝（非 SQLite backup API 热备快照），运行中备份可能带回滚/重放 WAL。
- `reap_exited` 由 monitor 周期执行（5s 级），不是即时回收；live 本次重启后未再触发真实 worker 正常退出路径，由单测覆盖。
- 备份文件会包含 events/pi/agent-context 中原有明文凭据（凭据治理按用户要求未做）；请勿随意外传 `.stackflowos/backups/`。
