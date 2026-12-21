# Playbook — agent v0.1 (freqtrade dry-run, Bybit BTC/USDT)

Spec: `.scratch/agent-v01-spec/spec.md` · Decisions: `.scratch/agent-v01-spec/map.md` · Strategy: `bot/user_data/strategies/EmaCrossBaseline.py`

All commands run from the **repo root**. Dependencies are managed by **uv** (`pyproject.toml` + `uv.lock`): run `uv sync` once to build `.venv`, and run every Python command as `uv run <command>` inside the project. Production runs unattended on the cloud host under systemd with tailnet-only access (§9); the remaining commands in §§0–8 remain valid for development, backtests and gate review.

## 0. One-time setup

1. `uv sync` — creates `.venv` from `uv.lock` (freqtrade, the dashboard web stack, pytest + ruff).
2. `uv run freqtrade install-ui` — downloads freqUI, served by the REST API.
3. Copy `bot/config-private.example.json` → `bot/config-private.json` (gitignored) and set a long random password and `jwt_secret_key` (also used as the dashboard session secret).
4. `uv run freqtrade download-data -c bot/config.json --timeframes 1h --timerange 20250101-` — fills the feather store (public OHLCV, no keys).
5. `uv run freqtrade recursive-analysis -c bot/config.json --timerange 20260901- -v` — confirm indicator variance ≈ 0% for the 100-candle startup window; raise `startup_candle_count` if not.
6. Optional backtest sanity: `uv run freqtrade backtesting -c bot/config.json --timerange 20260101-`.

## 1. Daily operation

**Start / stop** (on the cloud host; units installed in §9.2):

```bash
sudo systemctl start data-agent
sudo systemctl stop data-agent
```

**Re-arm** (the bot boots `STOPPED` by design — human-in-the-loop; from a tailnet device using `$BASE` and credentials from §9.4):

```bash
curl -sS -X POST "$BASE/api/v1/start" -u "freqtrade:$FREQTRADE_PASS"
```

**Dashboard**: open `http://127.0.0.1:8081` (companion dashboard, see §1a). Stock freqUI remains at `http://127.0.0.1:8080` as an optional localhost deep-dive only; on the cloud host the dashboard is exposed only through Tailscale Serve (§9.3).

**Daily check** — a 5-second look: companion dashboard state = `running`/`paused`/`stopped`/`unreachable` with no stale-loop warning, `systemctl is-active data-agent`, no new `ERROR` lines in `bot/bot.log`. The bot runs unattended on the cloud host under systemd (`Restart=always`, `RestartSec=15`); a crash or reboot brings it back `STOPPED`, so re-arm manually and log the action. The gate clock pauses while the bot is stopped or un-rearmed — note any such gaps in the weekly review file. Local development only: `uv run freqtrade trade --config bot/config.json --config bot/config-private.json --logfile bot/bot.log` from the repo root behaves the same way (boots `STOPPED`).

## 1a. Companion dashboard (localhost 8081, Tailscale Serve for remote)

A small FastAPI/Uvicorn/Jinja2 companion service under `bot/dashboard/` renders the at-a-glance overview, safe controls, decision-audit trail, experiments panel and health/log view. It runs as its **own process** and consumes the freqtrade REST API server-side from the gitignored private config, so it stays up and reports **bot unreachable** when the bot is down. It never auto-starts or auto-re-arms the bot.

**Run locally** (from repo root; private config must hold real `api_server.username` / `password` / `jwt_secret_key` and be mode `600`, never committed):

```
uv run python -m bot.dashboard --host 127.0.0.1 --port 8081 --private-config bot/config-private.json --bot-log bot/bot.log
```

For the v0.2 bot use `--bot-log bot/bot-v02.log` (and point `--bot-api-url` at its API if different). Optional flags: `--interventions docs/interventions.md`, `--decisions-dir bot/user_data/audit`, `--experiments-dir docs/experiments`, `--experiments-db <read-only sqlite ledger>`, `--stale-after 300`. Open `http://127.0.0.1:8081` and sign in with the private config `api_server` credentials. For a temporary/local test run, copy `bot/config-private.example.json` to a temp path and give it a strong throwaway password/secret; never commit it. Runtime databases (`.sqlite*`), logs, `.venv`, private config and the audit directory (`bot/user_data/audit/`) are gitignored.

**Keep both services loopback-only.** The dashboard defaults to `127.0.0.1:8081` and refuses non-loopback binds. Do not change freqtrade's `api_server.listen_ip_address` from `127.0.0.1` or expose 8080/8081 on the public interface.

**Remote access only through Tailscale Serve** (HTTPS inside the tailnet; never Tailscale Funnel / public internet). Use port 9443 for the dashboard (port 443 is owned by Caddy and port 8443 is used by the optional freqUI Serve in §9.3):

```
tailscale serve --bg --https=9443 http://127.0.0.1:8081
tailscale serve status
```

Open `https://<vps-host>.<tailnet>.ts.net:9443/` from a device in the tailnet. Tailscale terminates TLS and proxies to loopback; the dashboard auto-marks the session cookie `Secure` when it sees HTTPS (`X-Forwarded-Proto: https`), or pass `--secure-cookies` explicitly. Restrict the tailnet ACL to the captain's devices and keep cloud firewall rules closed for 8080/8081/443/8443/9443 on the public interface. A minimal systemd unit can run the same `uv run python -m bot.dashboard ...` command from the repo root with `Restart=on-failure`, `After=network-online.target tailscaled.service`, write access to `docs/interventions.md`, and read access to the logfile/private config. Confirm `ss -ltnp` shows `127.0.0.1:8080` and `127.0.0.1:8081` only.

**Safe controls and audit.** The dashboard exposes only `start`, `pause`, `stop` and per-trade `force-exit` (never `all`). Every action requires login, CSRF, confirmation, a non-empty single-line reason and server-side bot-state validation; one row is appended to `docs/interventions.md` only after the upstream action succeeds. There are no routes for force-entry, trade deletion, open-order cancellation, config reload or generic proxying. The decision-audit helper (`bot/user_data/strategies/decision_audit.py`) writes one JSONL record per pair-candle decision (including HOLD) under `bot/user_data/audit/` only in live/dry-run, and is behavior-neutral for signals. Experiments read `docs/experiments/*/run.json` plus optional read-only SQLite ledger and show an explicit empty state until the v0.3 runner lands.

**Dashboard smoke checklist** (prefer a temporary API port/DB, never the live dry-run database):

- [ ] `uv run pytest bot/tests -q` green; `uv run ruff check bot` clean.
- [ ] Dashboard starts with a temp/private config and login rejects bad credentials and missing/wrong CSRF; good login renders the overview with `HttpOnly`/`SameSite=Strict` session cookie.
- [ ] Bot down: dashboard still loads and shows `UNREACHABLE` (plus last known snapshot after a prior successful refresh); never crashes or auto-starts the bot. Bot stopped: shows `STOPPED` with Start/Re-arm enabled and pause/stop disabled.
- [ ] Bot running: state pill `RUNNING`, summary strip, open/closed trades (newest-first, entry/exit tags, PnL), decision-audit rows (HOLD included), experiments empty state, logfile + API log tails with ERROR/WARNING counts.
- [ ] Control action with confirmation + reason succeeds and appends exactly one row to `docs/interventions.md`; missing confirmation/reason or invalid state is rejected without appending; failed upstream action shows error without appending.
- [ ] `ss -ltnp` confirms `127.0.0.1:8080` and `127.0.0.1:8081` only; `tailscale serve status` shows HTTPS 9443 → `http://127.0.0.1:8081`; tailnet URL works from another captain device; Funnel is off and the URL is not public.
- [ ] No secrets, `.venv`, runtime DBs or audit JSONL are staged/committed.

## 2. Control surface (REST API)

All endpoints live on the REST API (bound to loopback `http://127.0.0.1:8080` on the host; use the tailnet `$BASE` and `-u` auth from §9.4 from another device).

| Action | Endpoint | Effect |
|---|---|---|
| Pause entries (exits keep managed) | `POST /api/v1/pause` | blocks new entries; resets on restart |
| Full stop | `POST /api/v1/stop` | halts loop; with `cancel_open_orders_on_exit` cancels unfilled orders |
| Force-exit a trade | `POST /api/v1/forceexit` | exits open trade immediately |
| List/add/delete locks | `GET/POST/DELETE /api/v1/locks` | manual entry-ban; persists in the DB |

Aliases: `/api/v1/stopentry` ≡ `/api/v1/stopbuy` ≡ `/api/v1/pause`. There is **no** `/api/v1/stopexit`.

**External kill switch** = stop the process (`sudo systemctl stop data-agent`, or `Ctrl+C` in a local dev run; SIGTERM takes the same shutdown path). Open positions are never force-exited on shutdown; they survive in the DB and are picked up after the next start + re-arm.

**Graceful unwind** (freqtrade docs pattern): `/api/v1/pause` → let open trade close by signal/stoploss or `/api/v1/forceexit` → `/api/v1/stop`.

## 3. Interventions policy

Allowed: **pause entries, force-exit, full stop, manual locks**.
Forbidden: **force-entering trades, editing the dry-run DB** — both poison attribution.

Every manual action gets one line in `docs/interventions.md`: date · action · command · reason · bot state.

## 4. Weekly review (gate evidence)

Record the output in **`docs/reviews/weekly-NNNN.md`** — one file per week, then anomalies and the eventual gate verdict (verdict lives in week 2's file, linked from `docs/interventions.md`). Refresh the feather store manually whenever a backtest is needed during the gate (re-run the `download-data` command — no scheduling).

Trade export for reports: `uv run freqtrade show-trades --db-url sqlite:///bot/tradesv3.dryrun.sqlite` (or `--print-json` for export).

SQL against the dry-run DB (open in any SQLite tool; inspect table names with `SELECT name FROM sqlite_master WHERE type='table';`):

- All closed trades: `SELECT id, pair, open_date, close_date, close_profit, close_profit_abs, exit_reason FROM trades WHERE is_open=0 ORDER BY close_date;`
- Stoploss-family exits: `SELECT * FROM trades WHERE exit_reason LIKE '%stop%';`
- Protection locks fired: inspect the `pair_locks`-equivalent table by lock reason (`Auto lock` = the always-on 1-candle lock; named locks = protections).
- Errors: scan `bot/bot.log` for `ERROR`/`WARNING` in the review window.

## 5. Gate to v0.2 (from the map)

Dry-run ends (and v0.2 model work unlocks) only when **all** hold:

1. ≥2 weeks in dry-run (downtime gaps — stopped or un-rearmed — noted per week; a strict-continuous requirement, if ever disputed, applies only to a post-realism-upgrade run),
2. ≥30 closed trades,
3. incident review clean: no unexplained restarts/crashes in the final week.

Record the gate verdict in `docs/interventions.md` with the numbers.

## 6. Realism upgrade — strictly AFTER the gate (one explicit step)

1. Create a Bybit **demo account** + demo funds on Bybit's demo page.
2. Create **demo-scoped API keys** there.
3. New config overlay: `"exchange": {"name": "bybit", "demo_trading": true, "api_key": ..., "secret": ...}` with `"dry_run": false` (the two are incompatible — verified).
4. Fresh database file (`dry-run trades must not taint stats`) via a new `db_url`.
5. Run in demo mode until the next evidence gate. The **real-money** switch (fresh DB, `dry_run: false`, real keys with no-withdrawal permissions, IP restriction, dedicated subaccount) is a separate future effort with its own verified checklist in the map's Decisions.

## 7. First-run smoke checklist

- [ ] `install-ui` done, freqUI reachable at the Tailscale Serve URL (§9.3) or on `127.0.0.1:8080` at the host after start
- [ ] `download-data` populated `bot/user_data/data/bybit/` with feather files
- [ ] `recursive-analysis` variance ≈ 0%
- [ ] `trade` starts without configuration errors
- [ ] `/ping` answers; `/start` re-arms; a golden-cross entry (or lock) eventually appears in freqUI
- [ ] `sudo systemctl stop data-agent` (or `Ctrl+C` locally) kills cleanly; restart boots STOPPED; re-arm works

## 8. v0.2 cutover (post-gate — `bot/config-v02.json`)

1. Record the v0.1 gate verdict in `docs/reviews/` and `docs/interventions.md`.
2. Stop the v0.1 process (`sudo systemctl stop data-agent` on the cloud host); the dry-run DB stays as the historical record.
3. Set `ALPHAVANTAGE_API_KEY` in the environment (news features need the archive; CryptoPanic `auth_token` optional later). On the cloud host, uncomment the `EnvironmentFile=-/home/hermes/.config/data-agent/env` line in `deploy/data-agent.service` and store the key there (mode 600).
4. Start v0.2: `uv run freqtrade trade --config bot/config-v02.json --config bot/config-private.json --logfile bot/bot-v02.log`, re-arm via REST as usual. On the cloud host, update `deploy/data-agent.service` to the v0.2 config/logfile, reinstall the units (§9.2) and restart the service instead of running the command locally.
5. News self-archive grows under `bot/user_data/news/av/`; features only exist from archive start — expect the classifier to train without news signal depth for the first ~3 weeks (train_period_days 30 vs archive age); that gap is a known limitation, noted in the weekly reviews.
6. The **same gate criteria re-apply to the v0.2 dry-run** (≥2 weeks, ≥30 trades, clean incident review) before any realism upgrade.
7. Backtest validation command: `uv run freqtrade backtesting --config bot/config-v02.json --freqaimodel LightGBMClassifier --timerange <range> --enable-protections`.

## 9. Server deployment and Tailscale

The bot runs unattended on the cloud host `hermes-ubuntu-4gb-nbg1-1` (Ubuntu 26.04, user `hermes`) from the checkout **`/home/hermes/work/data_agent`**, supervised by the systemd unit `data-agent.service`. The reviewed artifacts live in `deploy/`; the commands below install and operate them. All paths in `bot/config.json` are repo-root relative, so every bot command runs from `/home/hermes/work/data_agent`.

### 9.1 One-time host setup (as `hermes`)

```bash
sudo apt-get update
sudo apt-get install -y sqlite3 curl python3 git
curl -LsSf https://astral.sh/uv/install.sh | sh   # official uv installer -> ~/.local/bin/uv
export PATH="$HOME/.local/bin:$PATH"
APP_DIR=/home/hermes/work/data_agent
# Fresh host only, if the checkout does not exist yet:
# sudo install -d -o hermes -g hermes /home/hermes/work
# git clone git@github.com:wolpatr/data_agent.git "$APP_DIR"
git -C "$APP_DIR" pull --ff-only
( cd "$APP_DIR" && uv sync --locked )            # exact versions from uv.lock; no --upgrade during the gate
( cd "$APP_DIR" && uv run freqtrade install-ui )  # freqUI lives in .venv: re-run after every venv rebuild
( cd "$APP_DIR" && uv run pytest bot/tests -q )
( cd "$APP_DIR" && uv run ruff check bot )
```

Generate the private overlay once (random credentials, loopback only; **never commit secrets** — `bot/config-private.json` is gitignored and must stay mode 600):

```bash
python3 - <<'PY'
import json, secrets
from pathlib import Path
p = Path("/home/hermes/work/data_agent/bot/config-private.json")
cfg = {
    "api_server": {
        "enabled": True,
        "listen_ip_address": "127.0.0.1",
        "listen_port": 8080,
        "CORS_origins": [],
        "jwt_secret_key": secrets.token_hex(32),
        "username": "freqtrade",
        "password": secrets.token_urlsafe(32),
    }
}
p.write_text(json.dumps(cfg, indent=4) + "\n", encoding="utf-8")
p.chmod(0o600)
PY
git -C "$APP_DIR" check-ignore -v bot/config-private.json
```

Store the password in the captain's password manager (not in chat or git). Keep `listen_ip_address` **`127.0.0.1`**: the API and freqUI bind to loopback only, never `0.0.0.0`, never a published Docker port, and never the Caddy reverse proxy.

**Manual re-arm policy:** the bot boots `STOPPED` by design (`initial_state` is deliberately absent from `bot/config.json`). systemd supervises and restarts the process (`Restart=always`, `RestartSec=15`, `Type=notify` with `WatchdogSec=120`), but a restart, crash, or reboot brings it back `STOPPED`; trading resumes only when a human calls `POST /api/v1/start` over Tailscale and adds the row to `docs/interventions.md`. Do not add `initial_state: running` or an auto-rearm `ExecStartPost`.

### 9.2 Install the systemd units, backup and health check

```bash
APP_DIR=/home/hermes/work/data_agent
sudo install -m 644 "$APP_DIR"/deploy/data-agent.service /etc/systemd/system/
sudo install -m 644 "$APP_DIR"/deploy/data-agent-backup.service "$APP_DIR"/deploy/data-agent-backup.timer /etc/systemd/system/
sudo install -m 644 "$APP_DIR"/deploy/data-agent-healthcheck.service "$APP_DIR"/deploy/data-agent-healthcheck.timer /etc/systemd/system/
sudo install -d -m 755 /home/hermes/bin
sudo install -m 755 "$APP_DIR"/deploy/data-agent-backup /home/hermes/bin/
sudo install -m 755 "$APP_DIR"/deploy/data-agent-healthcheck /home/hermes/bin/
sudo systemd-analyze verify /etc/systemd/system/data-agent.service
sudo systemctl daemon-reload
sudo systemctl enable --now data-agent.service data-agent-backup.timer data-agent-healthcheck.timer
systemctl status data-agent.service --no-pager
journalctl -u data-agent.service -n 50 --no-pager
curl -fsS http://127.0.0.1:8080/api/v1/ping
```

The unit runs `.venv/bin/freqtrade trade --config bot/config.json --config bot/config-private.json --logfile bot/bot.log --sd-notify` directly (not via `uv run`); if the checkout moves, update the paths in `deploy/` and recreate `.venv`. The health check is optional and only probes loopback (`/api/v1/ping` then authenticated `/api/v1/show_config` every 5 minutes); it logs state/runmode and never re-arms.

### 9.3 Tailscale (tailnet-only access)

```bash
curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/resolute.noarmor.gpg | sudo tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null
curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/resolute.tailscale-keyring.list | sudo tee /etc/apt/sources.list.d/tailscale.list
sudo apt-get update
sudo apt-get install -y tailscale
sudo systemctl enable --now tailscaled
sudo tailscale up
```

**Auth note:** `sudo tailscale up` prints a login URL; the captain approves the device in their Tailscale account and enables HTTPS certificates + MagicDNS for the tailnet (needed for the `*.ts.net` Serve URL). Automated alternative: a tailnet auth key in a mode-600 file, `sudo tailscale up --auth-key="$(cat /home/hermes/.config/tailscale-authkey)"`, then delete the file — never paste keys into shell history. Verify with `tailscale status` and `tailscale ip -4`.

Allow tailnet traffic through UFW (existing rules keep only 22/tcp public; do **not** open 8080, 8081 or 8443 on `eth0`):

```bash
sudo ufw allow in on tailscale0
sudo ufw status verbose
```

Expose the loopback API to the tailnet only — HTTPS on **8443**, because the existing Caddy container already owns `0.0.0.0:443` (so Tailscale's default 443 Serve bind conflicts):

```bash
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8080
sudo tailscale serve status
curl -fsS https://hermes-ubuntu-4gb-nbg1-1.<tailnet>.ts.net:8443/api/v1/ping
```

Open `https://hermes-ubuntu-4gb-nbg1-1.<tailnet>.ts.net:8443` for freqUI (API under `/api/v1/...`). **Never run `tailscale funnel`** — Serve is tailnet-only; Funnel would publish the bot UI/API to the public internet. Leave Caddy's Caddyfile and Docker port publishing untouched.

### 9.4 Remote status, control and re-arm (from a tailnet device)

```bash
BASE=https://hermes-ubuntu-4gb-nbg1-1.<tailnet>.ts.net:8443
# status: state (stopped/running) + runmode
curl -sS "$BASE/api/v1/show_config" -u "freqtrade:$FREQTRADE_PASS"
# re-arm after start/restart (then log a row in docs/interventions.md)
curl -sS -X POST "$BASE/api/v1/start" -u "freqtrade:$FREQTRADE_PASS"
# pause entries (exits keep managed) / full stop / force-exit / locks
curl -sS -X POST "$BASE/api/v1/pause" -u "freqtrade:$FREQTRADE_PASS"
curl -sS -X POST "$BASE/api/v1/stop" -u "freqtrade:$FREQTRADE_PASS"
curl -sS -X POST "$BASE/api/v1/forceexit" -H 'Content-Type: application/json' -d '{"tradeid":"1"}' -u "freqtrade:$FREQTRADE_PASS"
curl -sS "$BASE/api/v1/locks" -u "freqtrade:$FREQTRADE_PASS"
```

Keep the password out of shell history (`~/.netrc` mode 600 or an env var). Every manual action gets a `docs/interventions.md` row and follows §2–§3. If `show_config` is unreachable, inspect via SSH: `systemctl status data-agent`, `journalctl -u data-agent -n 50`.

### 9.5 Local backup and restore

`data-agent-backup.timer` runs `/home/hermes/bin/data-agent-backup` daily at 03:30 UTC into `/home/hermes/backups/data-agent` (mode 700): SQLite online `.backup` of `bot/tradesv3.dryrun.sqlite` plus `PRAGMA integrity_check` (the DB is WAL mode — never `cp` it while running), a mode-600 copy of `bot/config-private.json`, the v0.2 `bot/user_data/news/` archive if present, and 30-day retention. Backups are local to the same disk; an offsite copy is a separate captain decision.

```bash
sudo systemctl start data-agent-backup.service   # manual test run
journalctl -u data-agent-backup.service -n 20 --no-pager
ls -l /home/hermes/backups/data-agent
```

**Restore:** `sudo systemctl stop data-agent` → move the current DB aside (keep it) and remove stale `-wal`/`-shm` → copy the chosen `tradesv3.dryrun-<stamp>.sqlite` to `bot/tradesv3.dryrun.sqlite` → `sqlite3 bot/tradesv3.dryrun.sqlite "PRAGMA integrity_check;"` (must print `ok`) → `sudo systemctl start data-agent` → re-arm via `POST /api/v1/start` and log the intervention.

### 9.6 Later: dashboard companion

The dashboard companion listens on **127.0.0.1:8081** and is exposed only through its own Tailscale Serve HTTPS port **9443** (see §1a; 443 remains owned by Caddy and 8443 serves freqUI). Do not publish 8081 on the public interface, add it to the Caddyfile, or expose it publicly.
