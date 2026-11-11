# Runbook

Production runs on one VPS with Docker Compose (`deploy/compose.prod.yml`):

| Service | Role |
|---|---|
| `caddy` | HTTPS (Let's Encrypt), HTTP→HTTPS redirect; the only service with public ports (80, 443) |
| `app` | Web UI (uvicorn), behind Caddy |
| `worker` | Research runs, retention (daily), integrity checks (hourly), alerts (every minute) |
| `migrate` | Runs `alembic upgrade head` once per deploy; app and worker wait for it |
| `db` | PostgreSQL 17, volume `pgdata`, not reachable from outside |
| `backup` | Daily encrypted off-server backup (restic), weekly restore check |
| `uptime-kuma` | Optional (`monitoring` profile, on by default): uptime checks, on `127.0.0.1:3001` only |
| `searxng` | Optional (`search` profile): free website search instead of Serper |
| `ollama` | Optional (`local-llm` profile): free local model instead of Anthropic for extraction |

Optional services run when their profile is in `COMPOSE_PROFILES` in `.env`
(e.g. `COMPOSE_PROFILES=monitoring,search`), then `dc up -d`.

Paths on the server: `/opt/customer-intel/shared/.env` (all settings and secrets),
`/opt/customer-intel/releases/<sha>/` (last 5 releases), `/opt/customer-intel/current`.

Every command below runs on the server from the current release:

```bash
cd /opt/customer-intel/current/deploy
alias dc='docker compose -p customer-intel -f compose.prod.yml'
```

## First install

1. Buy or pick the VPS (Ubuntu 22.04/24.04, 2 vCPU / 4 GB RAM or more). Create a DNS A record,
   e.g. `intel.example.com`, pointing at it.
2. Create the off-server backup target, e.g. a Backblaze B2 bucket and an application key
   restricted to it. (Any restic backend works: S3, B2, SFTP to another machine.)
3. From your Windows machine, in the repo:
   ```powershell
   .\deploy\deploy.ps1 -Server root@<vps-ip> -Install -Domain intel.example.com -AcmeEmail you@example.com
   ```
   This installs Docker, a firewall (SSH/HTTP/HTTPS only) and automatic security updates, and
   writes `/opt/customer-intel/shared/.env` with fresh secrets.
4. On the server, `nano /opt/customer-intel/shared/.env`:
   - Copy **PII_ENCRYPTION_KEY, PII_INDEX_KEY, RESTIC_PASSWORD** into your password manager.
     Losing the PII key makes stored contact details unreadable; losing the restic password
     makes the backups unreadable. Neither is in the backups.
   - Set `RESTIC_REPOSITORY` and, for S3/B2, `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`.
   - Recommended: `BACKUP_PING_URL` (a healthchecks.io check, daily) and `ALERT_WEBHOOK_URL`
     (Slack incoming webhook).
   - Add `ANTHROPIC_API_KEY` (with a spend limit set at console.anthropic.com). On the server
     every model task goes to Anthropic (`LLM_LOCAL_MODEL=off`); see the `local-llm` profile
     for the free local model. `YOUTUBE_API_KEY`, `PROVIDER_PRIMARY`, `PROVIDER_FALLBACK` when ready.
   - Website search: Google results through Serper; set `SEARCH_API_KEY` (serper.dev). Free
     option: `SEARCH_PROVIDER=searxng`, `SEARCH_FALLBACK=ddgs` and add `search` to
     `COMPOSE_PROFILES` (`SEARXNG_SECRET` is already generated).
5. Deploy: `.\deploy\deploy.ps1 -Server root@<vps-ip>`
6. Create the first tenant and admin (password prompted, not echoed):
   ```bash
   dc run --rm app python -m app.cli bootstrap --tenant "LGD USA LLC" --email you@example.com
   ```
7. Sign in at `https://intel.example.com/login` with the admin email and password.
8. Admin → Settings: set the monthly budget (the 80% alert needs one) and the per-customer cap.
9. Take a first backup and prove the restore: `dc exec backup backup.sh && dc exec backup verify-restore.sh`
10. Set up monitoring (next section).

## Monitoring

Three layers; set up all three. Uptime Kuma runs on the same server, so it cannot report the
server itself going down: the external check covers that.

**1. Uptime Kuma (on the server).** Open it through an SSH tunnel; it is never public:

```powershell
ssh -L 3001:127.0.0.1:3001 root@<vps-ip>     # then browse http://127.0.0.1:3001
```

First visit: create the admin account (save it in the password manager) and choose
**SQLite** as the database. Settings → Notifications: add the Slack webhook (same channel as
`ALERT_WEBHOOK_URL`) and apply it to every monitor. Kuma shares the stack's network, so
service names resolve. Add these HTTP(s) monitors, 60 s interval, 2 retries:

| Monitor | URL | Healthy when | Catches |
|---|---|---|---|
| App | `http://app:8000/healthz` | 200 | web process down or crashing |
| Worker | `http://app:8000/healthz/worker` | 200 (503 = no worker heartbeat for 90 s) | worker stopped, stuck or out of memory |
| Public site | `https://<DOMAIN>/healthz` | 200; turn on *Certificate expiry notification* | Caddy, DNS, HTTPS certificate |
| SearXNG (`search` profile only) | `http://searxng:8080/healthz` | 200 | free search down |
| Ollama (`local-llm` profile only) | `http://ollama:11434/api/version` | 200 | local model server down |

**2. Outside the server** (free tiers are enough):
- healthchecks.io check, period 1 day, grace 2 h, as `BACKUP_PING_URL`: alerts when a backup
  fails or does not run.
- UptimeRobot (or similar) on `https://<DOMAIN>/healthz/worker` every 5 min: alerts when the
  whole server, its network or Docker is down.

**3. In the app** (the worker checks every minute; open alerts show on Admin → Health and post
to `ALERT_WEBHOOK_URL` once when they open and once when they clear):

| Alert | Fires when (defaults; settings in `.env.example`) |
|---|---|
| Source … failing / Model … failing / Pipeline step … failed | 3+ failures in 5 min (and 50%+ of calls) |
| Fetching from … is failing | 30%+ of a platform's search/social calls fail over 60 min (20+ calls) |
| Research queue is not draining | the oldest customer ready to research has waited 120 min |
| Workspace … has used 80% of its monthly budget | this month's spend reaches 80%; a second alert at 100%, when research stops |
| Second-source audit disagrees | any SI-4 mismatch in 24 h |

Admin → **Costs and failures** shows spend, calls, tokens and error rates per day, model,
task, source and step, the queue's oldest waiting customer and the customers that gave up.

## Move off the laptop (checklist)

Tick each step in order. Nothing here touches the laptop's data until step 13.

**Before you start**
1. Accounts ready: VPS (Ubuntu 24.04, 2 vCPU / 4 GB; 8 GB if you will run `local-llm`), a DNS
   name, a Backblaze B2 bucket with an application key limited to it, the Serper key, an
   Anthropic key with a monthly spend limit, a Slack incoming webhook, a healthchecks.io
   check and an UptimeRobot account.
2. On the laptop, commit everything you want on the server (`deploy.ps1` ships `HEAD` only)
   and let running lists finish, or pause them on the Lists page.
3. Decide about data. **Fresh start** (recommended while there is little research): upload
   the ERP files again on the server; research is paid again (each list's page shows what
   it cost per customer on the laptop). **Carry over**:
   steps 7-8 below copy the laptop database.

**Server**
4. *First install* steps 1-4 (`deploy.ps1 -Install`, then edit `.env`). Keep
   `COMPOSE_PROFILES=monitoring`; add `search` / `local-llm` only if you use those.
5. *Carrying over only*: in the server's `.env`, replace `PII_ENCRYPTION_KEY` and
   `PII_INDEX_KEY` with the laptop's values (copy them from the laptop's `.env` with a text
   editor, never through chat or email). Without the same keys the copied contact details
   cannot be read. Save them in the password manager.
6. Deploy: `.\deploy\deploy.ps1 -Server root@<vps-ip>`.
7. *Carrying over only*, on the laptop (PowerShell; `docker compose cp` keeps the binary file
   intact, a `>` redirect would not):
   ```powershell
   docker compose exec db pg_dump -Fc -U customer_intel -f /tmp/laptop.dump customer_intel
   docker compose cp db:/tmp/laptop.dump .\laptop.dump
   scp .\laptop.dump root@<vps-ip>:/tmp/laptop.dump
   ```
8. *Carrying over only*, on the server:
   ```bash
   dc stop app worker
   dc cp /tmp/laptop.dump db:/tmp/laptop.dump
   dc exec db sh -c 'pg_restore --clean --if-exists --no-owner --no-privileges -U "$POSTGRES_USER" -d "$POSTGRES_DB" /tmp/laptop.dump'
   dc exec db rm /tmp/laptop.dump && rm /tmp/laptop.dump
   dc run --rm migrate && dc start app worker
   ```
   Then delete `laptop.dump` on the laptop too: it holds customer data. Users, lists and
   reports come across, so skip the next step.
9. *Fresh start only*: *First install* step 6 (bootstrap the tenant and admin).
10. Sign in, then Admin → Settings: monthly budget and per-customer cap.
11. Monitoring: all three layers in *Monitoring*. Check that a test alert reaches Slack
    (Kuma: *Test* on the notification).
12. Backups and the restore drill below. Do not upload real lists until both pass.

**Cut over**
13. Smoke test on the server: upload a small list (5-20 rows), run research, and check that
    Costs and failures shows the calls and their cost, a report opens, and the export downloads.
14. Stop the laptop stack so two workers never research (and pay for) the same customers:
    `docker compose stop app worker` in the repo on the laptop. Keep its data for two weeks as
    a fallback, then remove it once nightly backups and one Sunday restore check have passed.

### Restore drill

Do it before go-live, then every quarter and after any change to backups or secrets. It
proves the backups open with the saved secrets, not just that they exist.

1. Quick check (scratch database, live data untouched):
   `dc exec backup backup.sh && dc exec backup verify-restore.sh` → "restore check passed".
2. Full drill on a throwaway VPS (hourly billing; about 30 minutes):
   1. New VPS, `deploy.ps1 -Install` with a spare name such as `drill.intel.example.com`.
   2. In its `.env`: the saved `PII_ENCRYPTION_KEY`, `PII_INDEX_KEY`, `RESTIC_PASSWORD`,
      `RESTIC_REPOSITORY` and B2 credentials, all from the password manager. Leave
      `ANTHROPIC_API_KEY`, `SEARCH_API_KEY`, `ALERT_WEBHOOK_URL` and `BACKUP_PING_URL` empty,
      so the drill box can neither spend money nor raise alerts.
   3. Deploy, then `dc stop worker` at once, and restore:
      `dc stop app && dc exec backup restore.sh latest --replace-live-database && dc start app`,
      then `dc stop backup`: the drill box shares the production backup repository and must
      not add its own nightly backups to it.
   4. Sign in with your own account, open a recent report, and reveal one contact (proves
      the PII key matches). Note the snapshot date: that is how much data a loss would cost.
   5. Delete the drill VPS and its DNS record. Write the date, snapshot age and time taken
      in DECISIONS or your ops notes.

## ERP export pipeline (free stack)

1. Search: Google results through Serper (default, `SEARCH_PROVIDER=serper`): put the key from
   serper.dev in `SEARCH_API_KEY`. Free option instead: `SEARCH_PROVIDER=searxng`,
   `SEARCH_FALLBACK=ddgs` and `docker compose --profile search up -d searxng`.
2. Local model: install Ollama from ollama.com, then `ollama pull qwen2.5:3b`. The worker
   reaches it at `OLLAMA_URL` (Docker worker: `host.docker.internal:11434`, set in compose).
   Optional paid pitch: `ANTHROPIC_API_KEY`. All local: `LLM_PITCH_MODEL=ollama/qwen2.5:3b`.
3. Upload: the Lists page, or `POST /upload` with the file and the `X-CSRF-Token` header
   (token from `GET /research/token`). Re-uploading the same export updates by A/c ID.
4. Follow: `GET /batch/{id}` (progress, rejected rows, cost per customer, ranked call list);
   one customer: `GET /customer/{id}/report`.
5. Download: `GET /batch/{id}/export` - the file's own columns in order, then the CI columns
   (priority, website and evidence, pitch, call script, gaps, missing data, cost).
6. Social posts from Instagram/Facebook/X are off by default (DECISIONS D58). To switch the
   logged-out scrapers on: `SOCIAL_SCRAPERS_ENABLED=true`, restart the worker.

## Deploy a release

Commit first; the script ships `HEAD` exactly as committed.

```powershell
.\deploy\deploy.ps1 -Server root@<vps-ip>
```

On the server it: takes a pre-deploy backup (stops if that fails), builds images, runs
migrations, restarts app and worker, then checks `/healthz` and `/healthz/worker`.

**Rollback** (code only): `bash /opt/customer-intel/releases/<new-sha>/deploy/deploy.sh --rollback <old-sha>`.
If the bad release ran a migration the old code cannot read, also restore the pre-deploy
backup (below). Releases are listed in `/opt/customer-intel/releases`.

## Everyday checks

| What | Where |
|---|---|
| Alerts, worker status, error rates, integrity checks | Admin → **Health** |
| One customer's run, step by step | Health → *Trace*, or `/admin/runs/<run-id>` |
| Logs | `dc logs -f --tail 100 app worker` (JSON from Caddy: `dc logs caddy`) |
| Spend this month | Admin → **Settings** |
| Spend and failures per day, model, step; queue age | Admin → **Costs and failures** |
| Uptime of app, worker, search, local model | Uptime Kuma (SSH tunnel, see *Monitoring*) |
| Backups | `dc logs backup`, `dc exec backup restore.sh --list` |

## Backups

- Daily at `BACKUP_AT_UTC` (default 21:30 UTC = 03:00 IST): `pg_dump` plus a row-count
  manifest from the same snapshot, encrypted by restic, kept 14 daily / 8 weekly / 12 monthly.
- Sundays: `verify-restore.sh` restores the latest backup into a scratch database and checks
  every table's row count against the manifest. It never touches the live database.
- Each run pings `BACKUP_PING_URL` (success, or `/fail`); the monitor alerts if a day is missed.
- Run now: `dc exec backup backup.sh`; check now: `dc exec backup verify-restore.sh`.

## Restore (data loss or bad migration)

```bash
dc exec backup restore.sh --list                              # pick a snapshot
dc stop app worker
dc exec backup restore.sh <snapshot-id|latest> --replace-live-database
dc run --rm migrate python -m app.cli replay-erasures       # before app and worker start
dc start app worker
```

The script refuses without `--replace-live-database`, and checks row counts after restoring.

**Always replay erasures after a restore (D99, audit M6).** The dump is from the snapshot
night: a customer erased since, or an opt-out added since, comes back with it. Each erasure
and opt-out is also written to the erasure log (`ERASURE_LOG_PATH`, the `erasures` volume),
which a restore does not touch; `replay-erasures` applies it again and prints what it did. It
holds only ids and opt-out hashes, never contact details, and replaying twice changes nothing.


### Server lost entirely

1. New VPS, same DNS name, run step 3 of *First install*.
2. Replace the new `/opt/customer-intel/shared/.env` secrets with the saved
   `PII_ENCRYPTION_KEY`, `PII_INDEX_KEY`, `RESTIC_PASSWORD` and the backup settings.
3. Deploy. Put back the newest erasure log before restoring: it is in every snapshot,
   and the latest holds every erasure the others do:
   `dc exec backup sh -c 'restic restore latest --target /tmp/e --include /erasures.jsonl'`,
   then copy `/tmp/e/erasures.jsonl` into the `erasures` volume (`dc cp`).
4. Run the restore steps above with `latest`, including `replay-erasures`.

## Local PC note

On a Windows PC with Smart App Control, add `ANTHROPIC_API_KEY` and then run the worker in Docker (`docker compose up -d worker`), because Windows may block the AI library's compiled helper. Without a key the worker runs natively.

## Common problems

| Symptom | Check |
|---|---|
| Alert "Source … failing" | Provider status page and quota; Admin → Settings can switch the source off; the fallback takes over meanwhile |
| Alert "Model … failing" | Anthropic status, API key, monthly budget |
| Alert "Fetching from web is failing" | Serper dashboard: credits left, key valid. Costs and failures → *By source* shows which adapter. Free fallback meanwhile: `SEARCH_FALLBACK=ddgs` |
| Alert "Fetching from instagram/facebook/x is failing" | The site is blocking the logged-out scraper; it pauses itself after repeated blocks. If it persists, `SOCIAL_SCRAPERS_ENABLED=false` and `dc up -d worker` |
| Alert "Research queue is not draining" | `/healthz/worker`, `dc logs worker`. If the worker is busy, not stuck, the list is simply big: raise `ALERT_QUEUE_AGE_MINUTES` or `WORKER_CONCURRENCY` |
| Alert "Workspace … has used 80%/its whole monthly budget" | Costs and failures → which model or source spent it; raise the budget in Settings or wait for the month to turn |
| Gap "Instagram: no data source is set up yet" | No provider configured and the official API isn't approved: add `PROVIDER_PRIMARY` (Apify) and restart the worker |
| Many customers stop at "No website or business email domain" | Add a website column to the file, or turn on website search: free with `SEARCH_PROVIDER=searxng` (start `docker compose --profile search up -d searxng`, set `SEARXNG_SECRET`) and `SEARCH_FALLBACK=ddgs`, or a paid key (`SEARCH_API_KEY`); then research them again |
| "Website search failed" gaps | `curl http://127.0.0.1:8888/search?q=test&format=json` should answer; if SearXNG's engines are throttled, wait or switch the fallback on |
| Alert "Second-source audit disagrees" | Health → Source integrity; compare the account's posts in both providers before trusting new reports from that source |
| `/healthz/worker` 503 | `dc ps`, `dc logs worker`; `dc restart worker` |
| Runs stuck in "running" | Leases expire after 5 min and another worker resumes them; Health shows "stalled" |
| Batch paused | Budget cap reached; raise it on the batch or in Settings |
| Someone forgot their password | An admin: Users → ⋯ → Reset password (shows a one-time temporary password). Sole admin: `dc run --rm app python -m app.cli reset-password --email <admin>` |
| Wrong role, or no admin left to change it | Another admin: Users → ⋯ → Role. The app refuses to demote the last active admin; if one was deactivated, reactivate them first |
| Opt-out added by mistake | Privacy → the opt-out's ⋯ → Remove, with a reason (logged). Customers it held back can be researched again |
| Certificate not issued | DNS must point at the server and ports 80/443 be open: `dc logs caddy` |
| Disk filling | `df -h`, `docker system df`; logs rotate at 5 × 10 MB per service |

## Secrets rotation

- **Postgres password**: change it in the database (`ALTER USER`) and in `.env` (both
  `POSTGRES_PASSWORD` and `DATABASE_URL`), then `dc up -d`.
- **API keys, webhook URLs**: edit `.env`, `dc up -d app worker`.
- **PII keys**: never rotate in place (would need re-encrypting every record). Not supported
  in R1.
