# Culet

Turns an existing customer list (XLSX/CSV) into evidence-backed intelligence reports: verified website and business social profiles, a business profile where every claim cites its source, ranked opportunities and a pitch.

**Ask Culet** (`/assistant`) looks up any one customer by company name, mobile, website or email, researches them if they are new, and answers follow-up questions about them and the pitch in a chat.

- Product spec: [docs/PRD.md](docs/PRD.md)
- Phase 0 decisions: [docs/DECISIONS.md](docs/DECISIONS.md)
- Milestones and acceptance criteria: [docs/PLAN.md](docs/PLAN.md)
- Production install, deploys, backups, incidents: [docs/RUNBOOK.md](docs/RUNBOOK.md)
- Load test results: [docs/LOADTEST.md](docs/LOADTEST.md)

## Start it (Windows)

Double-click **`start.bat`**. It starts everything Culet needs, then opens the sign-in page:

1. **First run on a computer only:** runs `setup.ps1` (installs Git, uv and Docker Desktop if
   missing, creates `.env` with new keys, installs the Python packages, creates the database)
   and asks for the first admin's email and password (that is the account you sign in with).
   It also puts **Culet** and **Stop Culet** shortcuts on the desktop (`shortcuts.ps1` puts
   them back if they are deleted).
2. Docker Desktop, if it is not running (the first start can take a minute or two).
3. Postgres in Docker, then the database migrations.
4. Ollama, the local AI model, when the settings use it (the default), installing it and
   downloading the model (about 2 GB, once) if needed.
5. SearXNG, when `.env` chooses it for website search.
6. The web app and the research worker, each in its own minimised window.

Running it again is safe: anything already running is left alone. **`stop.bat`** closes the
web app and worker and stops the database; your data is kept, and research that was under way
resumes on the next start. Docker Desktop and Ollama keep running.

## Local development (Windows, PowerShell)

On a clean machine, one script installs the tools (Git, uv, Docker Desktop via winget),
creates `.env` with fresh vault keys, starts Postgres, migrates and optionally creates
the first admin:

```powershell
.\setup.ps1 -AdminEmail you@example.com -RunTests
```

The same steps by hand (Python 3.13 and [uv](https://docs.astral.sh/uv/) required):

```powershell
Copy-Item .env.example .env
uv sync
# Fill PII_ENCRYPTION_KEY and PII_INDEX_KEY in .env with two different keys from:
uv run python -c "from app.pii.crypto import generate_key; print(generate_key())"
docker compose up -d db
uv run python -m alembic upgrade head
uv run python -m app.cli bootstrap --tenant "LGD USA LLC" --email you@example.com
uv run python -m uvicorn app.main:app --reload
```

The Compose database listens on `127.0.0.1:5433` (`POSTGRES_PORT`), so it doesn't clash with a local PostgreSQL on 5432. Use `127.0.0.1`, not `localhost`: on Windows `localhost` tries IPv6 first and stalls.

Research runs in a separate worker process (Compose runs it as the `worker` service):

```powershell
uv run python -m app.worker
```

Sign in at http://127.0.0.1:8000/login. Admins add users under **Users**; leads upload lists under **Uploads**.

Health check: http://127.0.0.1:8000/healthz (worker: `/healthz/worker`). API docs (not in production): http://127.0.0.1:8000/api/v1/docs.

## Production

One VPS, Docker Compose: Caddy (automatic HTTPS) in front of the app, the worker, Postgres
and a backup service that keeps encrypted off-server copies (restic) and proves a restore
every week. Ship from Windows with:

```powershell
.\deploy\deploy.ps1 -Server root@<vps-ip>
```

First install, secrets, restore and incident steps: [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Checks

```powershell
uv run ruff check .
uv run ruff format --check .
uv run python -m pyright
uv run python -m pytest
```

Database tests use a separate `customer_intel_test` database (dropped and recreated per run) and skip when Postgres is down; CI sets `REQUIRE_DB=1` so they fail instead.

Run tools through `python -m` on Windows: Smart App Control blocks the unsigned `.exe` launchers that uv generates in `.venv\Scripts`.

CI runs the same checks plus `pip-audit` and a Docker build on every push.
