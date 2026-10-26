# Customer Intelligence

Turns an existing customer list (XLSX/CSV) into evidence-backed intelligence reports: verified website and business social profiles, a business profile where every claim cites its source, ranked opportunities and a pitch.

- Product spec: [docs/PRD.md](docs/PRD.md)
- Phase 0 decisions: [docs/DECISIONS.md](docs/DECISIONS.md)
- Milestones and acceptance criteria: [docs/PLAN.md](docs/PLAN.md)
- Production install, deploys, backups, incidents: [docs/RUNBOOK.md](docs/RUNBOOK.md)
- Load test results: [docs/LOADTEST.md](docs/LOADTEST.md)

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
