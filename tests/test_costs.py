"""Admin Costs page and its queries (app.ops.costs)."""

import datetime as dt
import uuid
from collections import Counter
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session, tenant_session
from app.main import create_app
from app.models import ImportBatch, LLMCall, ProviderCall, ResearchRun
from app.ops import costs
from app.research.pipeline import StepContext, StepResult
from app.research.queue import claim_next, process_run, set_research_status
from tests.factories import PASSWORD, Seed, add_user, seed_tenant
from tests.test_research_queue import (
    NoFetch,
    counting_steps,
    drain_steps,
    make_batch,
    start_batch,
)

pytestmark = pytest.mark.usefixtures("db_clean")


def _pause(seed: Seed, batch_id: uuid.UUID) -> None:
    with tenant_session(seed.tenant_id) as db:
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        set_research_status(db, batch=batch, action="pause", user_id=seed.admin_id, ip=None)
        db.commit()


YESTERDAY = dt.datetime.now(dt.UTC).replace(hour=12, minute=0, second=0) - dt.timedelta(days=1)


def _llm(
    seed: Seed,
    *,
    model: str = "claude-haiku-5-5",
    task: str = "extract",
    cost: str = "1.5",
    status: str = "ok",
    at: dt.datetime | None = None,
) -> None:
    with system_session() as db:
        db.add(
            LLMCall(
                tenant_id=seed.tenant_id,
                task=task,
                provider="anthropic",
                model=model,
                prompt_version="t",
                input_tokens=1000,
                output_tokens=200,
                cache_read_tokens=0,
                cache_write_tokens=0,
                cost_inr=Decimal(cost),
                latency_ms=5,
                status=status,
                **({"created_at": at} if at else {}),
            )
        )
        db.commit()


def _source(
    seed: Seed, *, status: str = "ok", cost: str = "0.05", at: dt.datetime | None = None
) -> None:
    with system_session() as db:
        db.add(
            ProviderCall(
                tenant_id=seed.tenant_id,
                platform="web",
                adapter="serper",
                operation="search",
                results=5,
                units=1,
                cost_inr=Decimal(cost),
                latency_ms=5,
                status=status,
                error_kind=None if status == "ok" else "timeout",
                **({"created_at": at} if at else {}),
            )
        )
        db.commit()


def _report(seed: Seed, days: int = 30) -> costs.CostReport:
    with tenant_session(seed.tenant_id) as db:
        return costs.report(db, days=days)


def test_totals_by_day_model_task_and_source() -> None:
    seed = seed_tenant("A", "a@a.test")
    _llm(seed, cost="1.5")
    _llm(seed, cost="0", status="error")
    _llm(seed, model="claude-sonnet-5-5", task="pitch", cost="4", at=YESTERDAY)
    _source(seed)
    _source(seed, status="error", cost="0", at=YESTERDAY)

    r = _report(seed)
    today = dt.datetime.now(dt.UTC).date()
    assert [(u.name, u.calls, u.errors, u.input_tokens, u.cost_inr) for u in r.by_day] == [
        (today.isoformat(), 3, 1, 2000, Decimal("1.55")),
        (YESTERDAY.date().isoformat(), 2, 1, 1000, Decimal("4")),
    ]
    assert (r.total.calls, r.total.errors, r.total.cost_inr) == (5, 2, Decimal("5.55"))
    assert [(u.name, u.calls, u.errors, u.output_tokens, u.cost_inr) for u in r.by_model] == [
        ("claude-sonnet-5-5", 1, 0, 200, Decimal("4")),  # most expensive first
        ("claude-haiku-5-5", 2, 1, 400, Decimal("1.5")),
    ]
    assert [u.name for u in r.by_task] == ["pitch", "extract"]
    assert [(u.name, u.calls, u.errors, u.ratio) for u in r.by_source] == [
        ("web / serper", 2, 1, 0.5)
    ]


def test_period_limits_what_counts() -> None:
    seed = seed_tenant("A", "a@a.test")
    _llm(seed, cost="2")
    _llm(seed, cost="7", at=dt.datetime.now(dt.UTC) - dt.timedelta(days=10))
    assert _report(seed, days=7).total.cost_inr == Decimal("2")
    assert _report(seed, days=30).total.cost_inr == Decimal("9")


def test_steps_queue_and_failed_runs() -> None:
    seed = seed_tenant("A", "a@a.test")
    start_batch(seed, make_batch(seed, 2))
    drain_steps(counting_steps(Counter(), cost=Decimal("0.25")))

    settings = get_settings()

    def boom(ctx: StepContext) -> StepResult:
        raise TimeoutError("page text that must not be shown")

    start_batch(seed, make_batch(seed, 1))
    with system_session() as db:  # last attempt: this failure gives up
        run = db.scalars(select(ResearchRun).where(ResearchRun.status == "queued")).one()
        run.attempts = settings.run_max_attempts - 1
        failed_id = run.id
        db.commit()
    assert claim_next("w1", settings) == failed_id
    process_run(
        failed_id, worker_id="w1", fetcher=NoFetch(), settings=settings, steps=[("x", boom)]
    )

    waiting = make_batch(seed, 3)
    start_batch(seed, waiting)
    paused = make_batch(seed, 1)
    start_batch(seed, paused)
    _pause(seed, paused)

    r = _report(seed)
    assert [(u.name, u.calls, u.errors, u.cost_inr) for u in r.by_step] == [
        ("one", 2, 0, Decimal("0.5")),
        ("two", 2, 0, Decimal("0.5")),
        ("x", 1, 1, Decimal("0")),
    ]
    assert (r.queue.queued, r.queue.ready, r.queue.running) == (4, 3, 0)
    assert r.queue.age_minutes(r.now) == 0
    (failed,) = r.failed_runs
    assert failed.run_id == failed_id
    assert failed.error == "TimeoutError during step after start"
    assert failed.attempts == settings.run_max_attempts


def test_queries_are_tenant_scoped() -> None:
    a = seed_tenant("A", "a@a.test")
    b = seed_tenant("B", "b@b.test")
    _llm(b, model="secret-model", cost="9")
    _source(b)
    start_batch(b, make_batch(b, 1))
    r = _report(a)
    assert r.by_day == r.by_model == r.by_source == r.by_step == []
    assert (r.queue.queued, r.queue.ready) == (0, 0)


def test_costs_page_admin_only() -> None:
    a = seed_tenant("A", "a@a.test")
    b = seed_tenant("B", "b@b.test")
    add_user(a, "lead@a.test", "lead")
    _llm(a, model="claude-haiku-5-5", cost="12.34")
    _llm(b, model="other-tenant-model", cost="99")

    client = TestClient(create_app(), follow_redirects=False)
    assert client.get("/admin/costs").status_code == 303  # signed out: to sign-in

    client.post("/login", data={"email": "lead@a.test", "password": PASSWORD})
    assert client.get("/admin/costs").status_code == 403

    admin = TestClient(create_app(), follow_redirects=False)
    admin.post("/login", data={"email": a.admin_email, "password": PASSWORD})
    page = admin.get("/admin/costs")
    assert page.status_code == 200
    assert "claude-haiku-5-5" in page.text
    assert "Rs 12.34" in page.text
    assert "other-tenant-model" not in page.text
    assert 'href="/admin/costs?days=30" aria-current="page"' in page.text
    assert admin.get("/admin/costs?days=7").status_code == 200
    assert admin.get("/admin/costs?days=0").status_code == 422
    assert admin.get("/admin/costs?days=91").status_code == 422
