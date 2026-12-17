# 运行与运维

本文回答"怎么把它跑起来、跑在哪、出了事看哪里"。架构与接口见
[architecture.md](architecture.md)。

---

## 1. 单机启动

```bash
python3 -m stackflowos doctor          # 先确认端口/目录/pynng
python3 -m stackflowos hub             # IPC 模式，Web 控制台 127.0.0.1:17800
python3 -m stackflowos hub --transport tcp --port 17800
```

前台运行时日志同时写 stderr 与 `.stackflowos/logs/stackflowos.log`。
Ctrl-C 会优雅关闭：先停 Agent 进程，再停失败域、聊天/扩展（含 pi 子进程）、传输，
最后清理 IPC socket。

### 状态目录

```
.stackflowos/
├── config.json              # 运行时配置覆盖（UI 设置保存到这里）
├── run/                     # IPC socket（sys.rpc.sock / sys.events.sock / <work_id>.*.sock）
├── agent-context.db         # Agent 对话上下文 SQLite（WAL；另有 -wal/-shm）
├── events/
│   ├── events.jsonl         # 当前事件流（append-only）
│   ├── events-<seq>-<ts>.jsonl.gz   # 压缩归档（storage.eventlog_rotate_*）
│   └── .last_seq            # 持久化序号水位（防重启重号）
├── logs/
│   ├── stackflowos.log
│   └── agents/<work_id>.log # 每个 worker 进程的 stdout/stderr
├── pi/<project_id>/         # pi --mode rpc 会话文件 + active-session.json（可选）
├── state/
│   ├── projects.json        # 项目/任务（原子替换）
│   ├── counters.json        # p-/t-/m- 计数器
│   ├── rules.json           # 放行/拒绝规则与 granted
│   ├── approvals.json       # 待审批 + 最近决策
│   ├── agents.json          # Agent 花名册快照
│   ├── chat.json            # 主对话 v2：threads + active_thread_id（紧凑 JSON）
│   ├── agent-chat/<id>.json # 每个 Agent 的独立对话线程
│   ├── autonomy.json        # 自治巡检报告/历史/策略计数
│   ├── llm_usage.json       # token/成本聚合（按项目/角色/provider/model）
│   ├── skills.json          # 全局/项目级 skill 启用状态
│   ├── lease_fencing.json   # 租约 fencing token 水位
│   ├── stackflowos.db       # 可选 SQLite 后端（storage.backend=sqlite）
│   └── memory/              # 项目记忆键值（或 SQLite 后端）
├── backups/                 # sfo backup 归档（0600；默认 <state>/backups）
├── projects/<p-id>/workspace/   # Agent 的全部产物
└── tmp/                     # 临时文件（启动时按 storage.tmp_keep_days 清理）
```

可选 SQLite 后端（`storage.backend=sqlite`）把 eventlog/memory/counters 放进
`state/stackflowos.db`（WAL + `user_version` 迁移）；projects/tasks 域仍是 JSON。
仓库根另有 `logs/operator/YYYY-MM-DD.log`（系统助手 `shell.exec` 审计日志，已
`.gitignore`；**不在** `<state>/` 与 `sfo backup` 覆盖范围内）。

**Agent 上下文库**：worker 的对话上下文（`agents.context_backend=sqlite`，默认开）
单独落在 **`.stackflowos/agent-context.db`**（`<state>/agent-context.db`，不是
`state/` 下；`agents.context_path` 可覆盖）：

- 一行一条消息（`scope` = agent id，append-only，便于审计谁在第几步看到了什么）；
- 预算 `agents.context_max_tokens`（默认 20000，与 provider 用同一套 estimator）；
- 超过 `context_compact_at`（默认 0.75）时，把较早的回合压成一条模型写的摘要，
  保留最近 `context_keep_tail`（默认 6）条；被压缩的行不删除，只是从"活动区"移出；
- worker 重启后自动续上该 agent 的上下文，不再从空历史开始；
- 关掉：`agents.context_backend = "off"`（退化为只在内存里保留）；清空：
  停 hub 与所有 worker 后删 `agent-context.db`（连同 `-wal`/`-shm`）。

**备份**：推荐 `sfo backup`（默认 `<state>/backups/`，manifest+sha256；
`deploy/stackflowos-backup.timer` 可每日自动执行），不要直接拷运行中的目录。
备份包含 `config.json`、`state/`、`projects/`、`events/`、`agent-context.db`
（含 `-wal`/`-shm`）与 `pi/`，排除 `run/tmp/logs/backups` 及仓库根
`logs/operator/`；它是运行中逐文件拷贝，**不是一致性快照**。
**恢复**：`sfo restore <archive>`（目标非空需 `--force`，会先自动备份当前状态）。
**导出**：`sfo export-events --format jsonl|csv --since <seq> --types approval.*`。
**重置**：停 hub 后删除 `.stackflowos/`；注意这会删掉项目工作区。

**自动清理**：启动时按 `storage.tmp_keep_days`（默认 7 天，0 禁用）清理
`<state>/tmp` 顶层过期项；按 `agents.roster_retention_days`（默认 7 天，0 禁用）
在启动与聚合循环清理超期终态 Agent 行（事件流保留完整历史）。正常退出的 worker
由 supervisor watchdog 回收进程与日志 fd，不再留下 zombie。

---

## 2. 端口

| 端口 | 用途 |
|---|---|
| `17800` | Web 控制台（HTTP + SSE），默认只绑 127.0.0.1 |
| `17820`–`17899` | TCP 模式下 sys 与各单元的 RPC/事件端口池 |

IPC 模式不占端口。端口池可在设置 → 网络里改；改完需重启 hub。

---

## 3. 进程模型与观察

- hub：一个进程，`work_id = sys.0`；同一 state 目录只允许一个 hub
  （`run/hub.lock` 独占，第二个会直接报错退出）。
- worker：每个 Agent 一个进程，由 supervisor 用
  `python -m stackflowos.worker` 拉起；日志在 `.stackflowos/logs/agents/`。
- 正常退出的 worker 会被 supervisor watchdog 周期回收（`AgentSupervisor.reap_exited`），
  不应再看到长期 zombie 或未关闭的日志 fd；超时/卡死由 `reap_stalled` 处理。
- pi（可选）：`pi.enabled=true` 时每个被打开的项目有一个 `pi --mode rpc` 子进程
  （Node ≥ 22.19）；`ps -ef | grep "pi --mode rpc"` 可查；归档/删除/完成项目或
  `POST /api/pi/stop` 会停掉对应进程；硬杀 hub（SIGKILL）可能留下孤儿，需手动
  `pkill -f "pi --mode rpc"`。
- 系统助手的 `shell.exec` 日志在仓库根 `logs/operator/YYYY-MM-DD.log`（不在
  `.stackflowos/`，也不进 `sfo backup`）；审计事件是 `operator.action`。
- 查看 `ps -ef | grep stackflowos.worker` 能看到每个工人的真实进程。
- 单元表（UI「单元」或 `GET /api/units`）里能看到 work_id、pid、地址、能力、心跳。
- 某个单元 offline 后，失败域会释放租约、按策略重启或隔离；相关任务会回到
  `todo` 供主理人重新派工。

### 故障排查顺序

1. **面板无数据**：`python3 -m stackflowos status` 能否拿到 `/api/state`；
   不能则 hub 没起或端口被占（`ss -ltnp | grep 17800`）。
2. **Agent 一直 spawning**：看 `.stackflowos/logs/agents/<work_id>.log`；
   常见原因是 sys RPC 地址不可达、端口池耗尽、项目不存在。
3. **任务卡在 waiting/审批**：UI「审批」里看 pending；规则没覆盖到当前
   scope。批准后 Agent 下一次轮询就会继续（默认 0.5s）。
   **对话仍提示离线模型**：确认设置页 provider=openai 且已保存；新版保存后会
   立即重建 provider，无需重启。用「测试连接」看具体 HTTP/连接错误。
   **审批超时**：默认 TTL 300s，过期按拒绝处理并写 `approval.timeout`（默认进
   webhook 通知）；`GET /api/approvals` 的 `timeouts` 与审批屏顶部横幅、toast
   可看到最近超时项；不会自动改派，需要人工补派或调规则。
4. **IPC 地址冲突/陈旧 socket**：停掉旧进程；allocator 启动时会清理自己的
   run 目录；必要时删除 `.stackflowos/run/*.sock`。
5. **事件流太大**：轮转文件可归档；`events.jsonl` 是权威审计，别随手删。
   `event.query`（Agent 工具与系统助手工具一致）在没给 `since`/正时间边界时返回
   最近 N 条；需要更早历史请给 `since`/`since_ts`，或缩小 `types`/`project_id`
   过滤后走 `sfo events` / API。
6. **端口池耗尽**：确认没有泄漏的 worker 进程；重启 hub 会回收。
7. **接入已有目录**：项目页「接入已有目录」或 `POST /api/projects/attach`
   `{path, name?, allow_writes?}`。默认只读；外部目录不会被删除。
   读写模式可用 `POST /api/projects/{id}/access` `{allow_writes}` 切换，
   或在对话里说“把 <项目名> 改成可写/只读”。
8. **清理项目**：项目详情右下角「归档」（保留工作区）或「删除项目」
   （输入项目名确认，永久删除记录/任务/工作区）。Agent 通过 `project.delete`
   工具发起时风险为 high，必须走审批；确认名不匹配会被拒绝。归档/删除/完成都会
   停掉该项目的 Agent 与 pi 进程；外部接入目录永不删除（缺骨架时健康检查是
   `warn`，不要对已有目录随意运行 `sfo project scaffold`）。
9. **过期审批一直挂着**：hub 每秒 sweep 过期项；Agent 死亡后其 pending 审批
   也会被自动 deny。重启 hub 会清理孤儿审批。
10. **对话「停止」后仍有进程**：本轮修复后停止会杀掉 operator shell 的整个进程组；
    若仍看到残留，先确认进程是否在 hub 重启前遗留，并检查 `logs/operator/` 与
    `operator.action` 事件。
11. **`chat.json` 损坏**：hub 启动时会把坏文件隔离为
    `.stackflowos/state/chat.json.corrupt-<ts>` 并以新默认话题启动；查看日志里的
    `corrupt ... moved to` 告警，必要时手工修复被隔离文件。
12. **备份失败/未执行**：`sfo backup-status` 看最近备份；systemd 部署执行
    `systemctl --user list-timers 'stackflowos-backup*'` 与
    `journalctl --user -u stackflowos-backup`；备份文件在 `<state>/backups/`。
13. **僵尸/泄漏排查**：`ps -ef | grep stackflowos.worker` 中不应长期出现
    `[python3] <defunct>`；若出现，检查 hub 日志中的 `exited-process reaper failed`。

---

## 4. 跨设备（TCP）

两种传输是同一套 NNG 协议。跨设备时：

1. hub 配置 `transport.mode = "tcp"`，`transport.host` 设为设备可达地址，
   `transport.advertise_host` 设为**远端能拨到的 hub 地址**（例如局域网 IP）。
   非 loopback 的 `transport.host` 必须同时显式设置
   `transport.allow_remote = true`；默认只允许 loopback，通配/网卡地址会被配置校验拒绝。
   Web 控制台若也要远程访问，用 `--host <具体IP> --allow-remote`（即
   `web.allow_remote = true`）。**远程必须启用 TLS**：设置 `web.tls_cert` /
   `web.tls_key`（或启动参数 `--tls-cert/--tls-key`），控制台会直接用 HTTPS 监听并给
   cookie 加 `Secure`；否则只应走 SSH 隧道/本机反代，启动时会打印明文告警。
2. 放行防火墙上的 sys RPC 端口与单元端口池。
3. 远端设备安装同一份代码（需要 `pynng`），在本地有自己的 `.stackflowos/`；
   用 attach 接入：
   ```bash
   stackflowos attach --sys tcp://<hub-ip>:17820 --role coder --project p-1
   ```
   它会向 hub 申请 work_id 与地址，在本机起一个 worker 进程；任务结束自动退出。
   也可以手动指定 `--task t-3`。

设备发现（可选）：设置 `cluster.discovery = "mdns"` 后，hub 通过标准库组播 DNS
广播 `_stackflowos._tcp.local`（TXT 带 node_id/transport/http_port/version），
`GET /api/discovery/peers` 列出发现的节点；`stackflowos.transport.discovery.discover_hubs()`
可供 worker/CLI 自动找 hub。默认 `off`，不引入额外依赖。

sys 仍是单点：`cluster.standby = true`（或 `hub --standby`）会启动一个**同状态目录冷备**
进程，它在 hub.lock 上等待，活动 hub 退出后接管。没有 quorum/复制，切换期间短暂不可用；
这是进程级 failover，不是 Raft。

---

## 5. 作为服务运行（systemd --user，推荐）

桌面用户不需要 root。`nohup` 只挡 SIGHUP，挡不住注销/会话清理的 SIGTERM；
而 hub 被 SIGTERM 时会**优雅退出（exit 0）**，所以 `Restart=on-failure` 不会拉起它。
必须用 `Restart=always`，并启用 linger（注销后仍存活）。仓库里同步维护的单元文件是
`deploy/stackflowos.service`（安装为 `~/.config/systemd/user/stackflowos-hub.service`），
以及每日备份用的 `deploy/stackflowos-backup.service` + `deploy/stackflowos-backup.timer`；
安装步骤与各字段说明见 [deploy/README.md](../deploy/README.md)。核心内容：

```ini
# ~/.config/systemd/user/stackflowos-hub.service
[Unit]
Description=StackFlowOS Hub
StartLimitIntervalSec=300
StartLimitBurst=10

[Service]
Type=simple
WorkingDirectory=/path/to/StackFlowOS
Environment=PYTHONUNBUFFERED=1
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
# 可选逃生门：无 TTY 且无法用 `sfo url`（control socket 不可用）时才需要。
EnvironmentFile=-%h/.config/stackflowos/web.env
# 参考主机另带 ExecStartPre=%h/.local/bin/stackflowos-prestart.sh 17800
# （清理 :17800 上的陈旧监听）；不需要时删掉该行即可。
ExecStart=/usr/bin/python3 -m stackflowos hub --port 17800
# 存活探针用匿名的 /healthz：它不需要登录 token，只报告 status/transport，
# 所以重启不会因为鉴权而失败（H1 之后 /api/health 需要 token）。
ExecStartPost=/usr/bin/curl -fsS -o /dev/null --connect-timeout 2 -m 3   --retry 30 --retry-delay 1 --retry-connrefused   http://127.0.0.1:17800/healthz
Restart=always
RestartSec=3
TimeoutStartSec=60
TimeoutStopSec=15
KillMode=control-group

[Install]
WantedBy=default.target
```

**登录 URL（非 TTY 部署，推荐）**：hub 在 `<state>/run/control.sock`（0600，
`SO_PEERCRED` 同 uid）提供 operator 控制面。同一台机器的终端里执行：

```bash
stackflowos url                 # 铸造一次性登录 URL
stackflowos url --status        # 查看 hub URL/TLS/会话数（不含数据）
```

URL 中的 launch token 只能兑换一次；兑换后浏览器拿到 HttpOnly/SameSite cookie。
这个设计不需要把 `SFO_WEB_TOKEN` 写盘，也适合 systemd/容器。

**逃生门**：若 control socket 不可用（非 Linux、无 `SO_PEERCRED`、跨容器挂载），
再显式设置 `SFO_WEB_TOKEN`（0600 env file）。它是长期 secret，同用户进程可读，
只作为最后手段；`Authorization: Bearer <token>` 仍可用于 CLI/自动化。

```bash
systemctl --user daemon-reload
systemctl --user enable --now stackflowos-hub.service
loginctl enable-linger "$USER"   # 注销/重启后用户服务仍启动
systemctl --user status stackflowos-hub.service
journalctl --user -u stackflowos-hub -f
```

**每日备份 timer**：`deploy/stackflowos-backup.service` 调
`/usr/bin/python3 -m stackflowos backup`（写入 `<state>/backups/`，按
`observability.backup_keep` 保留），`deploy/stackflowos-backup.timer` 每日触发
（`Persistent=true`，关机错过的下一次启动补跑）：

```bash
cp deploy/stackflowos-backup.service deploy/stackflowos-backup.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now stackflowos-backup.timer
systemctl --user list-timers 'stackflowos-backup*'
journalctl --user -u stackflowos-backup -n 50
```

定时备份是运行中逐文件打包，不是一致性快照（见 §6 与
[known-limitations.md](known-limitations.md) 第 12 条）；严格一致场景先停 hub 再
`sfo backup`。

建议再加一个 health timer（每分钟探活，卡死也能重启），或至少监控
`/healthz` 中的 `transport` 字段：HTTP 线程活着不代表 pynng IPC 活着。
`/healthz` 不需要 token（`/api/health` 需要），适合 systemd/监控脚本直接调用。
注意只重启“活着但不响应”的 hub：单元已经 `inactive`/`failed` 时交给 systemd 的
`Restart=always` + `StartLimitBurst` 处理，否则会跟手动 `stop` 打架，而且每分钟
`reset-failed` 会清掉启动限流，把一次启动失败变成整夜重试：

```bash
# ~/.local/bin/stackflowos-health.sh
unit=stackflowos-hub.service
state=$(systemctl --user is-active "$unit" 2>/dev/null || true)
[ "$state" = "active" ] || { echo "hub is ${state:-unknown}; leaving to systemd" >&2; exit 0; }
curl -fsS -m 3 --retry 2 --retry-delay 2 --retry-connrefused \
     -o /dev/null http://127.0.0.1:17800/healthz \
  || systemctl --user restart "$unit"
```

```bash
systemctl --user stop stackflowos-hub   # 手动 stop 不会被 always 拉起
systemctl --user restart stackflowos-hub
```

若需要 Web 暴露到局域网，建议前面加一层带鉴权的反代（Caddy/Nginx），并且
**不要**直接暴露 sys RPC 端口给不可信网络。

---

## 6. 安全加固清单

- [ ] Web 默认只绑 `127.0.0.1`；远程访问必须 TLS（`web.tls_*`）或 SSH 隧道。
- [ ] 多用户部署在 `web.users` 配置 `token_sha256` + `operator|viewer` 角色；
      viewer 只读，写操作在 admission/server 两层拒绝。
- [ ] 启用的 shell/worker 沙箱：`security.sandbox = "auto" | "landlock" | "bwrap"`。
      Landlock 限制写路径（workspace/tmp/logs）并在 ABI≥4 时 deny TCP；
      bwrap 需要非特权 user namespace，失败会明确记录 “unsandboxed”。
- [ ] 事件/审批通知：`observability.webhooks` 配置 IM/告警 webhook；
      `observability.notify_events` 默认含 `approval.requested` / `approval.expired` /
      `approval.timeout` / `failure.detected` / `agent.failed` / `sys.booted` /
      `sys.shutdown`；
      审批超时不会自动改派，请把超时通知接进值守渠道。
- [ ] 操作员助手：`operator.shell_commands` 保持最小白名单，必要时
      `security.allow_shell=false`；`shell.exec` 不进审批、模型可见原始输出，
      同 uid 可读文件不受 cwd 限制——审计在 `operator.action` 与
      `<repo>/logs/operator/`（不在备份内）。详见
      [known-limitations.md](known-limitations.md) 第 6 条。
- [ ] pi Agent：不需要时保持 `pi.enabled=false`；启用时只有 operator 能驱动，
      工具执行只审计、不进审批且没有 SFO 沙箱；归档/删除/完成会停进程，硬杀 hub
      后检查/清理孤儿 `pi --mode rpc`。详见 [known-limitations.md](known-limitations.md)
      第 7 条与 [team/pi.md](team/pi.md)。
- [ ] 监控：Prometheus 抓取 `GET /api/metrics`（需 Bearer token；文本格式）。
      `sfo_http_requests_total` 只统计经过 API 路由的 `/api/*`；`/healthz`、静态资源
      和 SSE 建连不计（在线 SSE 看 `sfo_sse_clients`）。
- [ ] 定时 `sfo backup`（`stackflowos-backup.timer`），并把 `<state>/backups/` 复制到
      异地；备份含 `config.json`（默认脱敏 secret 字段）、`state/`、`projects/`、
      `events/`、`agent-context.db` 与 `pi/`，排除 `run/tmp/logs/backups` 与仓库根
      `logs/operator/`（归档 0600，非一致性快照）。
- [ ] sys RPC/端口池只对受信网段开放。
- [ ] 项目工作区所在磁盘单独做配额/快照；Agent 的产物都在那里。
- [ ] 定期审阅「审批 → 规则」：`always` 规则等于长期授权，应设过期时间。
- [ ] 高风险能力（`shell.exec`、`fs.delete`、`unit.control`、`sys.config`）
      默认不写自动放行规则。
- [ ] 不要把 API key 写进仓库；用环境变量或运行时配置（UI 里显示为 `***`）。
- [ ] 定期备份整个 `.stackflowos/`（推荐 `sfo backup` + 异地副本）并做 restore 演练；
      单独备份 `config.json` 的 secret 时注意其默认脱敏行为。

---

## 7. 升级 / 迁移

- 代码升级后重启 hub；`projects.json` 等状态在 `version: 1` 内兼容，`chat.json`
  会在首次启动时从 v1/带镜像 v2 迁移到 v2（`threads` + `active_thread_id`，不再写
  顶层 `messages`/`summary` 镜像）；旧 v1 仍能被新代码读取迁移，但回退到旧版本时
  新 v2 文件不会被完整识别（看不到对话内容），升级前请保留备份。
- 迁移机器：优先 `sfo backup` → 新机器 `sfo restore`；或停 hub 后拷整个目录。
  IPC 地址会按新路径重新分配（地址不是持久身份，`work_id` 才是）。
- 如果改了 `transport.mode` 或 `web.port`，设置页会提示 `restart_required`。
- 切换到 SQLite：先 `sfo storage-migrate --dry-run` 看差异，再
  `sfo storage-migrate`；设置 `storage.backend = "sqlite"` 后重启 hub。
  JSON 文件仍保留（可回退），但事件序号以数据库水位为准。
  **运行期被 SQLite 接管的只有 eventlog / memory / counters**；`projects/tasks`
  仍由 `ProjectStore` 读写 `state/projects.json`。`--include-projects` 只是把
  `projects.json` 复制进 SQLite 的 `state/projects` KV 作为**未来迁移的副本**，
  运行期不读它，不是"连项目/任务域一起搬"。`agents.json`、`chat.json`、
  `agent-chat/`、`autonomy.json`、`approvals.json`、`rules.json`、leases 也仍是
  JSON/独立库；迁移后可用 `python -m stackflowos.storage.consistency --state-dir
  .stackflowos` 检查漂移。
- `agents.context_backend=sqlite` 的上下文库位于 `<state>/agent-context.db`，与
  `state/stackflowos.db` 分开，不参与上述迁移；升级/迁移时随整个 state 目录或
  `sfo backup` 一起走。
- 事件轮转由 `storage.eventlog_rotate_bytes / eventlog_rotate_keep` 控制；
  跨归档的 `since`/查询/SSE 续传会自动回放，不需要手工拼接。
- 升级后首启会按 `storage.tmp_keep_days` 清理 `<state>/tmp`、按
  `agents.roster_retention_days` 清理超期终态 Agent；坏 `chat.json` 会被隔离为
  `chat.json.corrupt-<ts>`（不会阻止启动），升级前可先备份。

## 8. 单元、能力与 Agent 控制面

- 单元页/API：`GET /api/units`（含 summary）、`GET /api/units/{id}`（描述符 + 依赖 +
  20 条状态事件）、`POST /api/units/{id}/probe`、`POST /api/units/{id}/actions`
  （`probe|restart|disable|enable|drain|undrain`，只接受描述符声明的动作）。
  服务单元是 in-process 逻辑单元，不做假 pid/地址；进程化失败域见 units-plan Phase 3。
- 能力目录：`GET /api/capabilities?type=tool|skill|plugin|mcp_tool&project_id=`。
  工具由 `tool.0` 提供，skill 由 `skill.0`，插件每个 `plugin.<id>`，MCP 每个
  `mcp.<name>`；`available` 由 provider 单元状态实时推导。
- 技能：`config.skills.dirs` 下放 `SKILL.md` 或 `skill.json`；`GET /api/skills`，
  `POST /api/skills/{id}/enable|disable`（可选 `project_id`）；启用的技能按 trigger/
  角色/项目注入 Agent system prompt。
- 插件：`config.plugins.dirs` 下放 `stackflow.plugin.json`；受信 in-process 插件
  通过 Cordis effect 注册/注销，`POST /api/plugins/{id}/load|unload`。
- MCP：`config.mcp.servers[]` 配置 stdio server；`GET /api/mcp/servers`，
  `connect/disconnect`，`GET /api/mcp/tools`，`POST /api/mcp/call`（走审批/审计）。
- 权限视图：`GET /api/permissions?project_id=&agent_id=` 返回角色/默认策略/规则
  相关性/待审批的只读投影（viewer 可读）；它是启发式展示，实际判定由
  `PolicyEngine` 完成。审批超时用 `GET /api/approvals` 的 `timeouts` 与
  `approval.timeout` 事件查看。
- pi：`GET /api/pi/status` 看 runtime 表与 `pi.0` 单元；`GET /api/pi/state` 首次
  请求会拉起进程；`POST /api/pi/stop` 停项目进程；归档/删除/完成项目自动停。
- 事件流/会话/指标：`GET /api/events/stream`（SSE）与 `GET /api/events` /
  `GET /api/console`；`/api/sessions`（列表/轮换/撤销/登出）；`GET /api/metrics`
  （Prometheus 文本，需认证；进程内计数重启归零）。
- 系统助手：`operator` 工具目录（`operator.action` 审计，不进审批）；`shell.exec`
  白名单/超时/输出上限/沙箱受 `operator.*` 与 `security.*` 控制，停止本轮会杀进程组，
  日志见仓库根 `logs/operator/`。
- Agent：`GET /api/agents/queue` 查看按优先级排队的派工；`agents.max_workers` 满时
  自动排队、worker 退出补位；`agents.task_timeout_s` / `max_tool_calls_per_task`
  超限转为 blocked；运行中 Agent 通过 `unit.configure` 热更新限制/模型。
  attached-rw 项目可开 `security.workspace_git`：每任务一个分支、任务结束提交，
  `GET /api/projects/{id}/git` 查看、`POST .../git/rollback` 回滚。
