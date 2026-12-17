# Deploying StackFlowOS

Two supported deployment shapes:

1. **Container** (`deploy/Dockerfile`) -- one hub process, state in `/data`.
2. **systemd user units** -- bare-metal / VM install for one operator:
   `deploy/stackflowos.service` (installed as `stackflowos-hub.service`) plus
   `deploy/stackflowos-backup.service` / `deploy/stackflowos-backup.timer` for
   daily backups.

The hub is a single process: web console + L2 orchestration + pynng transport.
Workers are short-lived child processes it spawns. There is **no cluster
consensus** in this version; HA means *cold standby on a shared state
directory* (see [Cold standby](#cold-standby)).

---

## Container

```bash
docker build -f deploy/Dockerfile -t stackflowos:hub .
docker volume create sfo-data
docker run -d --name sfo \
  -p 127.0.0.1:17800:17800 \
  -v sfo-data:/data \
  -e SFO_WEB_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')" \
  stackflowos:hub
docker logs -f sfo            # hub log
docker inspect sfo --format '{{.State.Health.Status}}'
```

* `/data` holds `config.json`, `state/` (`projects.json`, `counters.json`,
  `rules.json`, `approvals.json`, `agents.json`, `chat.json`, `agent-chat/`,
  `autonomy.json`, `memory/`, ...), `events/` (JSONL + archives), `logs/` (hub
  + worker logs), `projects/<id>/workspace/`, `backups/`, `run/`, `tmp/`,
  `pi/` (pi sessions) and `agent-context.db` (WAL-capable SQLite; the
  `-wal`/`-shm` siblings appear next to it). Back `/data` up as a unit; the
  container itself is stateless. Operator shell logs are written under
  `$SFO_ROOT/logs/operator/` (`/app/logs/operator` in the image, not on the
  `/data` volume), so they are not covered by backups or container recreate.
* The image runs as UID/GID `10001` (`sfo`); if you bind-mount a host directory
  instead of a named volume, `chown -R 10001:10001` it first.
* `SFO_WEB_TOKEN` pins the browser login token. Without it the hub prints a
  fresh token to the TTY, which containers usually lack -- set the variable or
  the console is not reachable. The token is a long-lived escape hatch; prefer
  `stackflowos url` from a same-uid shell when the control socket is available.
* The image exposes `17800/tcp` (console) and the transport pool
  `17820-17899/tcp`. The default transport is `ipc://` (worker sockets inside
  the same container/namespace). To let workers on other hosts connect, switch
  to TCP **and** explicitly allow it:

  ```jsonc
  // /data/config.json
  {"transport": {"mode": "tcp", "host": "0.0.0.0", "allow_remote": true,
                 "advertise_host": "10.0.0.5"}}
  ```

  TCP without TLS is plaintext; keep it on a private network or tunnel it.
  Remote workers authenticate with protocol-v2 unit tokens issued at spawn
  time (passed in the child environment, never argv/logs).
* pi Agent requires the `pi` CLI and Node >= 22.19 on the hub host; the image
  does not ship Node/pi. Leave `pi.enabled=false` (default) in containers.
* The system assistant's `shell.exec` and pi are operator-only features: they
  do not use the approval queue and are not sandboxed by SFO (see
  [known-limitations.md](../docs/known-limitations.md) §6-7). In a container
  they run as UID `10001` with whatever is mounted into `/data`.

### Healthcheck

`GET /healthz` is anonymous and returns only liveness (`status`, `transport`);
`GET /api/health` (authenticated) additionally reports units, extensions,
eventlog/lease sub-reports (when wired) and is what the app dashboard polls.
The Docker `HEALTHCHECK` and the systemd `ExecStartPost` both use `/healthz`.

---

## systemd user units

The repository ships the unit files that mirror the reference host:

| Repo file | Installed as | Purpose |
|---|---|---|
| `deploy/stackflowos.service` | `~/.config/systemd/user/stackflowos-hub.service` | hub process |
| `deploy/stackflowos-backup.service` | `~/.config/systemd/user/stackflowos-backup.service` | oneshot `python3 -m stackflowos backup` |
| `deploy/stackflowos-backup.timer` | `~/.config/systemd/user/stackflowos-backup.timer` | daily 03:30 (local), `Persistent=true` |

Install (single operator, no root required):

```bash
mkdir -p ~/.config/systemd/user ~/.config/stackflowos
cp deploy/stackflowos.service ~/.config/systemd/user/stackflowos-hub.service
cp deploy/stackflowos-backup.service deploy/stackflowos-backup.timer \
   ~/.config/systemd/user/
install -m 0600 /dev/null ~/.config/stackflowos/web.env
printf 'SFO_WEB_TOKEN=%s\n' "$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')" \
  > ~/.config/stackflowos/web.env
systemctl --user daemon-reload
systemctl --user enable --now stackflowos-hub.service
systemctl --user enable --now stackflowos-backup.timer
loginctl enable-linger "$USER"        # start at boot / survive logout
systemctl --user status stackflowos-hub.service
journalctl --user -u stackflowos-hub.service -f
```

### What the shipped hub unit does

* `WorkingDirectory=/home/nihao/work/workspace/StackFlowOS` and
  `ExecStart=/usr/bin/python3 -m stackflowos hub --port 17800` -- **edit both**
  if the checkout lives elsewhere or uses a virtualenv
  (`/path/to/venv/bin/stackflowos hub --port 17800`).
* `EnvironmentFile=-/home/nihao/.config/stackflowos/web.env` provides the
  non-TTY login token (`SFO_WEB_TOKEN`, mode 0600). Optional `SFO_STATE_DIR`
  can override the default `<repo>/.stackflowos`. Adjust the absolute path if
  your user/home differs.
* `ExecStartPre=%h/.local/bin/stackflowos-prestart.sh 17800` is a reference-host
  helper that frees a stale listener on :17800 before boot. If the script is
  absent on your host, remove that line or install an equivalent guard; the
  hub itself refuses to share a state directory (`run/hub.lock`).
* `ExecStartPost` probes the anonymous `http://127.0.0.1:17800/healthz`
  (so a 401 from the authenticated `/api/health` cannot fail the start).
* `Restart=always` + `RestartSec=3` + `StartLimitIntervalSec=300` /
  `StartLimitBurst=10`: a clean SIGTERM exit (manual stop or logout) would not
  be restarted by `Restart=on-failure`, which is why the unit uses `always`.
  A manual `systemctl --user stop stackflowos-hub` is not restarted.
* `KillMode=control-group` + `TimeoutStopSec=15`: stopping the unit signals the
  whole cgroup; the hub stops workers/pi children and exits gracefully.
* Output goes to the user journal (`SyslogIdentifier=stackflowos-hub`).

**Login URL (non-TTY, recommended)**: when a TTY is unavailable, mint a
one-time login URL through the operator control socket
(`<state>/run/control.sock`, mode 0600, `SO_PEERCRED` same-uid):
`stackflowos url` / `stackflowos url --status`. Once exchanged for a cookie, a
launch token cannot be replayed (`web.launch_token_single_use=true`).
`SFO_WEB_TOKEN` in `web.env` is the fallback escape hatch when the control
socket is unavailable; it is a long-lived secret readable by same-uid
processes, so rotate it and keep the file 0600.

### Backup timer

`stackflowos-backup.service` runs the same command an operator would run by
hand:

```bash
/usr/bin/python3 -m stackflowos backup
```

It writes `<state>/backups/sfo-backup-*.tar.gz` (mode 0600, manifest + sha256),
keeps `observability.backup_keep` archives (default 7), and masks secret-looking
fields in `config.json` as `***` unless `--include-secrets` is passed
explicitly. `WorkingDirectory` points at the repository so `-m stackflowos`
resolves the same package/state root as the hub; it also loads `web.env`
(useful for `SFO_STATE_DIR`). `Nice=10` + `IOSchedulingClass=idle` keep it out
of the interactive path.

The timer fires daily at **03:30 local time** with `Persistent=true` and a
10-minute randomized delay; a machine that was off at 03:30 catches up on the
next boot/login. Manual run / verification:

```bash
systemctl --user start stackflowos-backup.service
journalctl --user -u stackflowos-backup.service -n 50
sfo backup-status
systemctl --user list-timers 'stackflowos-backup*'
```

The hub does not need to be stopped for the timer, but an online backup is a
per-file copy, **not a consistent snapshot** (see Backup and restore below).

### Health timer (optional)

`/healthz` returns 503 when the pynng transport is down, so it distinguishes
"HTTP thread alive" from "hub actually working". Keep it out of the `inactive`
/`failed` path (let systemd's `Restart=always` handle that) and only restart a
unit that is `active` but not answering:

```bash
unit=stackflowos-hub.service
state=$(systemctl --user is-active "$unit" 2>/dev/null || true)
[ "$state" = "active" ] || exit 0
curl -fsS -m 3 --retry 2 --retry-delay 2 --retry-connrefused \
     -o /dev/null http://127.0.0.1:17800/healthz \
  || systemctl --user restart "$unit"
```

### Security notes

* The hub keeps `NoNewPrivileges`/`ProtectSystem` out of the shipped unit
  because Agent shells/workspaces need normal user access to the checkout and
  state directory; the security model is cooperative (same OS user, optional
  `security.sandbox=landlock|bwrap|auto`). See
  [docs/known-limitations.md](../docs/known-limitations.md) §2.
* `operator.shell.exec` logs live under `<repo>/logs/operator/` (gitignored) and
  are **not** included in `sfo backup`; include them in your own audit/backup
  retention if you rely on them.
* `web.tls_cert`/`web.tls_key` enable HTTPS directly (cookie gets `Secure`);
  non-loopback binds still require explicit `web.allow_remote=true` /
  `--allow-remote` and are discouraged without TLS or a trusted reverse proxy.

---

## TLS and remote access

The console binds loopback by default and **refuses** `0.0.0.0` / other
non-loopback hosts unless explicitly allowed (`web.allow_remote=true` or
`stackflowos hub --allow-remote`). Allowing a remote bind does not add
authentication by itself -- every `/api/*` call still requires a browser
session or bearer token, but the transport is plaintext unless TLS is on.
Built-in HTTPS listening is implemented:

1. **SSH tunnel** -- keep the bind on `127.0.0.1`, `ssh -L 17800:127.0.0.1:17800 host`.
2. **Built-in TLS** -- set a certificate/key pair and let the hub serve HTTPS:

   ```jsonc
   {"web": {"host": "0.0.0.0", "allow_remote": true,
            "tls_cert": "/data/tls/fullchain.pem",
            "tls_key": "/data/tls/privkey.pem",
            "tls_min_version": "TLSv1.2"}}
   ```

   Both files are required together; a half-configured pair fails loudly at
   config load. Mount `/data/tls` read-only. `web.trusted_hosts` adds exact
   `host[:port]` authorities when a proxy rewrites the authority. Non-loopback
   binds without TLS are logged and surfaced in `server.security_notes`.
3. **Reverse proxy** (nginx/Caddy) terminating TLS, proxying to
   `127.0.0.1:17800`, and passing `Host`/`Origin` unchanged. If the proxy
   rewrites the authority, add the public name to `web.trusted_hosts` or the
   Host admission check will reject it.

Remote **workers** need the TCP transport, not just the web console: set
`transport.mode=tcp`, `transport.host=0.0.0.0`, `transport.allow_remote=true`
and `transport.advertise_host` to the address workers should dial. Worker RPC
uses protocol-v2 tokens issued by the hub at spawn time; the token travels in
the child environment, never argv or logs.

mDNS discovery is off by default. Set `cluster.discovery=mdns` (or
`"discovery": "mdns"` in `config.json`) to announce the hub as
`_stackflowos._tcp.local`; `GET /api/discovery/peers` lists what the hub sees.
Workers can find a hub with
`python -c "from stackflowos.transport.discovery import discover_hubs; print(discover_hubs(2))"`.
Multicast is link-local: it does not cross routers/VPNs without extra setup, so
keep `transport.advertise_host` for routed deployments.

---

## Cold standby (not Raft)

`cluster.standby=true` (CLI `--standby`) starts a **second process on the same
state directory** that does not serve traffic while another hub holds the
state-dir lock (`<state>/run/hub.lock`, `flock`). It polls the lock every
`cluster.standby_poll_s` and takes over when the active process exits. The
lock/wait logic lives in `App._acquire_hub_lock`; it is not an external
cluster service.

Semantics and limits:

* **Shared state directory is mandatory** (same host or a single-writer
  filesystem such as a network volume that honours `flock`). Two independent
  copies of the state are *not* a cluster.
* **Not quorum-based**: there is no Raft/Paxos, no leader election, no log
  replication. If the active hub is merely paused (VM freeze, SIGSTOP, network
  partition of a remote filesystem), the standby cannot distinguish "dead"
  from "stuck" -- only process exit or lock release triggers takeover.
* **Brief unavailability during failover**: the standby must notice the lock
  release (`standby_poll_s`, default 2s), boot its services and load the state.
  SSE clients reconnect with `?since=<last_seq>`; the event log/archives make
  durable replay lossless (ephemeral `*.delta` events are not replayable).
  Expect seconds of downtime, not zero.
* **Single writer**: never run two hubs against the same state without the
  standby lock. The lock is the only guard; concurrent writers corrupt JSON
  state and duplicate `seq` numbers.
* **Fencing helps with leases, not storage**: lease fencing tokens
  (`cluster.lease_fencing`, persisted in `<state>/state/lease_fencing.json`)
  stop a paused worker from acting on a stale lease after failover. They do
  not make the JSON stores multi-writer.
* The web console/port must be free for the standby; the standby waits on the
  lock before serving, so run it as a separate process/unit (same host is
  fine): e.g. a second unit whose `ExecStart` adds `--standby` and uses the
  same `WorkingDirectory`/state directory. The shipped
  `stackflowos-hub.service` is the active instance.

Cold standby is a pragmatic "restart on failure" story for a single operator,
not a multi-node database. If you need real HA, run one hub and replicate
backups, or put an external supervisor (Kubernetes/systemd) in front of a
single instance.

---

## Backup and restore

`sfo backup` (and `stackflowos-backup.timer`) archives the durable state into
`<state>/backups/sfo-backup-YYYYmmdd-HHMMSS-<rand>.tar.gz` (mode 0600, manifest
with per-file sha256). Layout:

```
manifest.json
config.json               # secret-looking fields masked as *** by default
state/...                 # projects/counters/rules/approvals/agents/chat/
                          # agent-chat/autonomy/memory/skills/lease_fencing...
projects/<id>/workspace/...
events/...                # events.jsonl + rotations
agent-context.db(-wal|-shm)   # when present
pi/...                    # when present (session files + active-session.json)
```

Excluded: `run/`, `tmp/`, `logs/`, `backups/` and the repo-root
`logs/operator/`. `agent-context.db` is copied as files, not via SQLite's
online backup API, and the archive is not a point-in-time snapshot.

Two consistent options when you need strict consistency:

1. **Stopped copy** (always consistent): stop the hub, then run `sfo backup`
   (or archive the state directory), then start again:

   ```bash
   systemctl --user stop stackflowos-hub.service
   sfo backup
   systemctl --user start stackflowos-hub.service
   ```

   For containers: `docker run --rm -v sfo-data:/data -v "$PWD":/backup busybox tar -czf /backup/sfo.tgz -C /data .`
2. **Online copy** (`sfo backup` while running): usually fine for audit
   history + workspaces, but event seq, JSON state, `agent-context.db` and pi
   sessions may come from slightly different instants. For SQLite-level
   consistency, use `sqlite3 "${state}/state/stackflowos.db" ".backup ..."`
   and `sqlite3 "${state}/agent-context.db" ".backup ..."` plus a tar of the
   remaining files.

Restore: `sfo restore <archive>` (non-empty target requires `--force`, and it
automatically backs up the current state first). Restore validates the
manifest/checksums, refuses path escapes/links/duplicates, fills `***` config
placeholders from the target machine's current values, and **replaces the whole
state directory** (so excluded `run/tmp/logs/backups` are not carried over;
an archive stored inside the state dir is preserved into the new `backups/`).
Old archives taken before the agent-context/pi coverage fix will not contain
`agent-context.db` or `pi/`.

Restore by hand: start the hub with an empty/new state dir, stop it, replace
the directory contents, and start again; run `stackflowos doctor` afterwards.
Retention: `observability.backup_keep` (default 7) limits `sfo backup` archives.

Event log archives (`events/events-*.jsonl.gz`) are kept
`storage.eventlog_rotate_keep` deep (default 5; rotation at 64MB). The JSONL
files can be replayed into SQLite with:

```bash
python -m stackflowos.storage.migrate --state-dir /data --sqlite-path /data/state/stackflowos.db --dry-run
python -m stackflowos.storage.migrate --state-dir /data --sqlite-path /data/state/stackflowos.db
```

Run the migration **before** setting `SFO_STORAGE_BACKEND=sqlite` /
`storage.backend=sqlite`; an empty database ignores pre-existing JSONL history.
`--include-projects` only copies `projects.json` into the SQLite `state/projects`
KV for a future migration -- the running hub still reads/writes
`state/projects.json` (projects/tasks are not taken over by SQLite).

---

## Upgrade

1. Back up (above). The timer usually has a recent archive; take a fresh one
   if you are about to change state formats.
2. Read `docs/architecture.md` §14 and `docs/team/*.md` for interface changes.
3. Build/pull the new image or `pip install --upgrade .` into the venv.
4. Stop, start, check `GET /healthz` and `stackflowos doctor`.
5. Rollback = restore the previous image/venv and the backup directory. The
   JSON stores are version-tagged (`projects.json` version 1; `chat.json` is
   migrated to v2 on first boot and no longer writes top-level
   `messages`/`summary` mirrors); SQLite uses `PRAGMA user_version` migrations
   that only move forward -- keep the backup taken before the upgrade.
6. Workers are spawned fresh by the supervisor, so a hub restart also
   replaces workers; interrupted tasks are reset/reclaimed, not silently
   marked done. On boot the hub also prunes expired `tmp/` entries and
   terminal roster rows (`storage.tmp_keep_days` / `agents.roster_retention_days`,
   default 7 days; set to 0 to disable).
7. pi processes are stopped on hub shutdown; a hard SIGKILL can leave
   `pi --mode rpc` orphans on the same host -- check `ps -ef | grep "pi --mode rpc"`
   and stop them before resuming pi work.

---

## Troubleshooting

| Symptom | Where to look |
|---|---|
| console returns 401 | `SFO_WEB_TOKEN` in `web.env`, `stackflowos status --token`, `stackflowos url`, token single-use setting |
| `config error: web.host ... allow_remote` | deliberate: pass `--allow-remote` or set `web.allow_remote=true` |
| health `status: degraded` | transport not running; check port/lock conflicts, `journalctl --user -u stackflowos-hub` |
| `/healthz` 503 | pynng transport down (HTTP thread alive); check hub log and port/lock conflicts |
| `/api/discovery/peers` empty | `cluster.discovery=mdns`, multicast blocked, port 5353 already used by avahi (both can share, check logs) |
| worker cannot connect | `transport.mode=tcp`, `advertise_host`, firewall, token in child env |
| second hub exits `UNAVAILABLE` | expected: one hub per state directory; use `--standby` for cold standby |
| backup timer did nothing | `systemctl --user list-timers 'stackflowos-backup*'`, `journalctl --user -u stackflowos-backup.service`, `sfo backup-status`; `Persistent=true` fires on next boot if missed |
| backup archived no `agent-context.db`/`pi/` | archive predates the coverage fix, or those paths did not exist; take a fresh `sfo backup` |
| zombie worker / open log fd | should be reaped by the supervisor watchdog; check hub log `exited-process reaper failed`; restart hub if pre-fix |
| pi screen says not enabled / 503 | `pi.enabled=false`, or `pi.command`/Node missing (`GET /api/pi/status` shows `available`); check `docs/team/pi.md` |
| pi process outlives a hard-killed hub | orphans in their own session: `pkill -f "pi --mode rpc"` or `POST /api/pi/stop` |
| approvals silently vanished | check `GET /api/approvals` → `timeouts`, `approval.timeout` events/notifications; default TTL 300s fails closed |
| operator assistant ran a host command | expected: `operator.shell.exec` bypasses approval by design; review `operator.action` and `<repo>/logs/operator/` |
