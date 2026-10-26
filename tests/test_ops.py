import datetime as dt
from collections import Counter
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session
from app.main import create_app
from app.models import Alert, ProviderCall, ResearchRun, RunStep
from app.ops import alerts, health
from app.research.pipeline import StepContext, StepResult
from app.research.queue import claim_next, process_run
from tests.factories import PASSWORD, Seed, seed_tenant
from tests.test_research_queue import NoFetch, counting_steps, drain_steps, make_batch, start_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def _provider_calls(seed: Seed, statuses: list[str], adapter: str = "provider_primary") -> None:
    with system_session() as db:
        for status in statuses:
            db.add(
                ProviderCall(
                    tenant_id=seed.tenant_id,
                    platform="instagram",
                    adapter=adapter,
                    operation="posts",
                    results=0,
                    units=0,
                    cost_inr=Decimal(0),
                    latency_ms=5,
                    status=status,
                    error_kind=None if status == "ok" else "timeout",
                )
            )
        db.commit()


def test_every_step_is_traced_with_outcome() -> None:
    seed = seed_tenant("A", "a@a.test")
    start_batch(seed, make_batch(seed, 1))
    drain_steps(counting_steps(Counter(), cost=Decimal("0.5")))

    start_batch(seed, make_batch(seed, 1))
    settings = get_settings()

    def boom(ctx: StepContext) -> StepResult:
        raise TimeoutError("page text that must not be stored")

    run_id = claim_next("w1", settings)
    assert run_id is not None
    process_run(run_id, worker_id="w1", fetcher=NoFetch(), settings=settings, steps=[("x", boom)])

    with system_session() as db:
        rows = db.scalars(select(RunStep).order_by(RunStep.started_at)).all()
    assert [(r.step, r.outcome) for r in rows] == [("one", "ok"), ("two", "ok"), ("x", "failed")]
    assert rows[0].cost_inr == Decimal("0.5")
    assert rows[2].error_kind == "TimeoutError"
    assert rows[2].attempt == 1


def test_repeated_provider_failures_open_one_alert_then_resolve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted: list[dict[str, str]] = []

    def fake_post(url: str, *, json: dict[str, str], timeout: float) -> httpx.Response:
        posted.append(json)
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.example.com/x")
    monkeypatch.setattr(alerts.httpx, "post", fake_post)
    get_settings.cache_clear()
    settings = get_settings()
    seed = seed_tenant("A", "a@a.test")

    _provider_calls(seed, ["ok", "error", "error"])
    with system_session() as db:
        assert alerts.evaluate(db, settings) == []  # 2 failures: below the threshold

    _provider_calls(seed, ["error"])
    with system_session() as db:
        opened = alerts.evaluate(db, settings)
        assert [a.key for a in opened] == ["provider:instagram:provider_primary"]
        assert alerts.evaluate(db, settings) == []  # still firing: no second notification
    assert len(posted) == 1
    assert "provider_primary failing for instagram: 3 of 4" in posted[0]["text"]

    with system_session() as db:  # failures age out of the window
        for call in db.scalars(select(ProviderCall)):
            call.created_at = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=10)
        db.commit()
        resolved = alerts.evaluate(db, settings)
        assert [a.resolved_at is not None for a in resolved] == [True]
        assert db.scalars(select(Alert).where(Alert.resolved_at.is_(None))).all() == []
    assert posted[1]["text"].startswith("[Customer Intelligence] Resolved")


def test_low_error_ratio_does_not_alert() -> None:
    seed = seed_tenant("A", "a@a.test")
    _provider_calls(seed, ["ok"] * 7 + ["error"] * 3)
    with system_session() as db:
        assert alerts.evaluate(db, get_settings(), notify=False) == []


def test_step_failures_alert() -> None:
    seed = seed_tenant("A", "a@a.test")
    settings = get_settings()

    def boom(ctx: StepContext) -> StepResult:
        raise ConnectionError

    start_batch(seed, make_batch(seed, 3))
    while (run_id := claim_next("w1", settings)) is not None:
        process_run(
            run_id, worker_id="w1", fetcher=NoFetch(), settings=settings, steps=[("x", boom)]
        )
        with system_session() as db:
            run = db.get(ResearchRun, run_id)
            assert run is not None
            run.next_attempt_at = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
            db.commit()
    with system_session() as db:
        assert [a.key for a in alerts.evaluate(db, settings, notify=False)] == ["step:x"]


def test_worker_probe_and_health_pages() -> None:
    seed = seed_tenant("A", "a@a.test")
    client = TestClient(create_app(), follow_redirects=False)
    assert client.get("/healthz/worker").status_code == 503

    with system_session() as db:
        health.beat(db, worker_id="host:1", started_at=dt.datetime.now(dt.UTC), threads=2)
    assert client.get("/healthz/worker").json() == {"status": "ok", "workers": 1}

    start_batch(seed, make_batch(seed, 1))
    settings = get_settings()

    def boom(ctx: StepContext) -> StepResult:
        raise TimeoutError

    run_id = claim_next("w1", settings)
    assert run_id is not None
    process_run(run_id, worker_id="w1", fetcher=NoFetch(), settings=settings, steps=[("x", boom)])
    _provider_calls(seed, ["ok", "error"])

    client.post("/login", data={"email": seed.admin_email, "password": PASSWORD})
    page = client.get("/admin/health")
    assert page.status_code == 200
    assert "1</b><span>Worker running" in page.text
    assert "instagram / provider_primary" in page.text
    assert f"/admin/runs/{run_id}" in page.text
    trace = client.get(f"/admin/runs/{run_id}")
    assert trace.status_code == 200
    assert "TimeoutError" in trace.text


def test_health_is_tenant_scoped() -> None:
    a = seed_tenant("A", "a@a.test")
    b = seed_tenant("B", "b@b.test")
    _provider_calls(b, ["error"])
    start_batch(b, make_batch(b, 1))
    drain_steps(counting_steps(Counter()))
    with system_session() as db:
        b_run = db.scalars(select(ResearchRun)).one().id

    client = TestClient(create_app(), follow_redirects=False)
    client.post("/login", data={"email": a.admin_email, "password": PASSWORD})
    assert "provider_primary" not in client.get("/admin/health").text
    assert client.get(f"/admin/runs/{b_run}").status_code == 404
