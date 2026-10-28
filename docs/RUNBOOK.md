# Runbook

Production runs on one VPS with Docker Compose (`deploy/compose.prod.yml`):

| Service | Role |
|---|---|
| `caddy` | HTTPS (Let's Encrypt), HTTP→HTTPS redirect; the only service with open ports (80, 443) |
| `app` | Web UI (uvicorn), behind Caddy |
| `worker` | Research runs, retention (daily), integrity checks (hourly), alerts (every minute) |
| `migrate` | Runs `alembic upgrade head` once per deploy; app and worker wait for it |
| `db` | PostgreSQL 17, volume `pgdata`, not reachable from outside |
| `backup` | Daily encrypted off-server backup (restic), weekly restore check |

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
   - Add `ANTHROPIC_API_KEY`, `YOUTUBE_API_KEY`, `PROVIDER_PRIMARY`, `PROVIDER_FALLBACK` when ready.
   - Website search: Google results through Serper; set `SEARCH_API_KEY` (serper.dev). Free
     option: SearXNG + ddgs (see "ERP export pipeline").
5. Deploy: `.\deploy\deploy.ps1 -Server root@<vps-ip>`
6. Create the first tenant and admin (password prompted, not echoed):
   ```bash
   dc run --rm app python -m app.cli bootstrap --tenant "LGD USA LLC" --email you@example.com
   ```
7. Sign in at `https://intel.example.com/login`; you are taken to two-step sign-in setup.
   Save the recovery codes.
8. Take a first backup and prove the restore: `dc exec backup backup.sh && dc exec backup verify-restore.sh`
9. Add an uptime monitor (e.g. healthchecks.io or UptimeRobot) on
   `https://intel.example.com/healthz/worker`: it returns 503 when no worker is running.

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
dc start app worker
```

The script refuses without `--replace-live-database`, and checks row counts after restoring.

### Server lost entirely

1. New VPS, same DNS name, run step 3 of *First install*.
2. Replace the new `/opt/customer-intel/shared/.env` secrets with the saved
   `PII_ENCRYPTION_KEY`, `PII_INDEX_KEY`, `RESTIC_PASSWORD` and the backup settings.
3. Deploy, then run the restore steps above with `latest`.

## Local PC note

On a Windows PC with Smart App Control, add `ANTHROPIC_API_KEY` and then run the worker in Docker (`docker compose up -d worker`), because Windows may block the AI library's compiled helper. Without a key the worker runs natively.

## Common problems

| Symptom | Check |
|---|---|
| Alert "Source … failing" | Provider status page and quota; Admin → Settings can switch the source off; the fallback takes over meanwhile |
| Alert "Model … failing" | Anthropic status, API key, monthly budget |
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
| Admin locked out of 2FA | Another admin: Users → Reset two-step. Sole admin: `dc run --rm app python -m app.cli reset-2fa --email <admin>` |
| Certificate not issued | DNS must point at the server and ports 80/443 be open: `dc logs caddy` |
| Disk filling | `df -h`, `docker system df`; logs rotate at 5 × 10 MB per service |

## Secrets rotation

- **Postgres password**: change it in the database (`ALTER USER`) and in `.env` (both
  `POSTGRES_PASSWORD` and `DATABASE_URL`), then `dc up -d`.
- **API keys, webhook URLs**: edit `.env`, `dc up -d app worker`.
- **PII keys**: never rotate in place (would need re-encrypting every record). Not supported
  in R1.
