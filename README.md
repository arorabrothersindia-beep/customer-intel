# Customer Intelligence

Turns an existing customer list (XLSX/CSV) into evidence-backed intelligence reports: verified website and business social profiles, a business profile where every claim cites its source, ranked opportunities and a pitch.

- Product spec: [docs/PRD.md](docs/PRD.md)
- Phase 0 decisions: [docs/DECISIONS.md](docs/DECISIONS.md)
- Milestones and acceptance criteria: [docs/PLAN.md](docs/PLAN.md)

## Local development (Windows, PowerShell)

Requires Python 3.13 and [uv](https://docs.astral.sh/uv/).

```powershell
Copy-Item .env.example .env
uv sync
# Fill PII_ENCRYPTION_KEY and PII_INDEX_KEY in .env with two different keys from:
uv run python -c "from app.pii.crypto import generate_key; print(generate_key())"
uv run python -m uvicorn app.main:app --reload
```

Health check: http://127.0.0.1:8000/healthz. API docs: http://127.0.0.1:8000/api/v1/docs.

## Checks

```powershell
uv run ruff check .
uv run ruff format --check .
uv run python -m pyright
uv run python -m pytest
```

Run tools through `python -m` on Windows: Smart App Control blocks the unsigned `.exe` launchers that uv generates in `.venv\Scripts`.

CI runs the same checks plus `pip-audit` and a Docker build on every push.
