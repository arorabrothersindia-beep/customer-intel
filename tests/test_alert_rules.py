"""Budget, fetch-failure and queue-age alert rules (app.ops.alerts)."""

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session, tenant_session
from app.models import Alert, ImportBatch, LLMCall, ProviderCall, ResearchRun, Tenant
from app.ops import alerts
from app.research.queue import set_research_status
from tests.factories import Seed, seed_tenant
from tests.test_research_queue import make_batch, start_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def _pause(seed: Seed, batch_id: uuid.UUID) -> None:
    with tenant_session(seed.tenant_id) as db:
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        set_research_status(db, batch=batch, action="pause", user_id=seed.admin_id, ip=None)
        db.commit()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _keys(prefix: str) -> list[str]:
    with system_session() as db:
        firing = alerts.check_rules(db, get_settings(), _now())
    return sorted(f.key for f in firing if f.key.startswith(prefix))


def _spend(seed: Seed, inr: str) -> None:
    with system_session() as db:
        db.add(
            LLMCall(
                tenant_id=seed.tenant_id,
                task="pitch",
                provider="anthropic",
                model="claude-sonnet-5-5",
                prompt_version="t",
                input_tokens=100,
                output_tokens=50,
                cache_read_tokens=0,
                cache_write_tokens=0,
                cost_inr=Decimal(inr),
                latency_ms=5,
                status="ok",
            )
        )
        db.commit()


def _budget(seed: Seed, inr: str) -> None:
    with system_session() as db:
        tenant = db.get(Tenant, seed.tenant_id)
        assert tenant is not None
        tenant.monthly_budget_inr = Decimal(inr)
        db.commit()


def _calls(
    seed: Seed,
    statuses: list[str],
    *,
    platform: str = "web",
    error_kind: str = "timeout",
    minutes_ago: int = 0,
) -> None:
    at = _now() - dt.timedelta(minutes=minutes_ago)
    with system_session() as db:
        for i, status in enumerate(statuses):
            db.add(
                ProviderCall(
                    tenant_id=seed.tenant_id,
                    platform=platform,
                    adapter=f"adapter{i % 4}",  # spread out: the per-adapter rule stays quiet
                    operation="search",
                    results=0,
                    units=1,
                    cost_inr=Decimal(0),
                    latency_ms=5,
                    status=status,
                    error_kind=None if status == "ok" else error_kind,
                    created_at=at,
                )
            )
        db.commit()


def test_budget_alert_at_warning_share_and_again_when_used_up() -> None:
    seed = seed_tenant("A", "a@a.test")
    unlimited = seed_tenant("B", "b@b.test")
    _budget(seed, "100")
    _spend(seed, "79")
    _spend(unlimited, "5000")  # no budget set: never alerts
    assert _keys("budget") == []

    _spend(seed, "1")
    assert _keys("budget") == [f"budget:{seed.tenant_id}"]
    with system_session() as db:
        firing = {f.key: f for f in alerts.check_rules(db, get_settings(), _now())}
    warn = firing[f"budget:{seed.tenant_id}"]
    assert "used 80% of its monthly budget (Rs 80.00 of Rs 100.00)" in warn.message
    assert warn.details == {"spent_inr": 80.0, "budget_inr": 100.0, "pct": 80}

    _spend(seed, "25")
    assert _keys("budget") == [f"budget-stop:{seed.tenant_id}", f"budget:{seed.tenant_id}"]


def test_budget_alert_opens_once_and_resolves_when_budget_raised() -> None:
    seed = seed_tenant("A", "a@a.test")
    _budget(seed, "10")
    _spend(seed, "9")
    settings = get_settings()
    with system_session() as db:
        assert [a.key for a in alerts.evaluate(db, settings, notify=False)] == [
            f"budget:{seed.tenant_id}"
        ]
        assert alerts.evaluate(db, settings, notify=False) == []
    _budget(seed, "1000")
    with system_session() as db:
        resolved = alerts.evaluate(db, settings, notify=False)
        assert [a.resolved_at is not None for a in resolved] == [True]
        assert db.scalars(select(Alert).where(Alert.resolved_at.is_(None))).all() == []


def test_budget_warning_share_follows_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONTHLY_BUDGET_WARN_RATIO", "0.5")
    seed = seed_tenant("A", "a@a.test")
    _budget(seed, "100")
    _spend(seed, "50")
    assert _keys("budget") == [f"budget:{seed.tenant_id}"]


def test_fetch_failure_rate_over_the_hour() -> None:
    seed = seed_tenant("A", "a@a.test")
    _calls(seed, ["ok"] * 13 + ["error"] * 6)  # 19 calls: below the minimum
    assert _keys("fetch") == []
    _calls(seed, ["ok"])  # 6 of 20 = 30%
    assert _keys("fetch") == ["fetch:web"]
    with system_session() as db:
        (firing,) = [
            f for f in alerts.check_rules(db, get_settings(), _now()) if f.key == "fetch:web"
        ]
    assert firing.message == "Fetching from web is failing: 6 of 20 calls in the last 60 min"
    assert _keys("provider") == []  # spread thin, the 5-minute per-adapter rule stays quiet


def test_fetch_rule_ignores_answers_old_calls_and_low_rates() -> None:
    seed = seed_tenant("A", "a@a.test")
    _calls(seed, ["ok"] * 10 + ["error"] * 10, platform="instagram", error_kind="not_found")
    _calls(seed, ["error"] * 30, platform="facebook", minutes_ago=61)
    _calls(seed, ["ok"] * 15 + ["error"] * 5, platform="youtube")  # 25%
    assert _keys("fetch") == []


def test_fetch_rule_thresholds_follow_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALERT_FETCH_MIN_CALLS", "4")
    monkeypatch.setenv("ALERT_FETCH_ERROR_RATIO", "0.5")
    monkeypatch.setenv("ALERT_FETCH_WINDOW_MINUTES", "10")
    seed = seed_tenant("A", "a@a.test")
    _calls(seed, ["error"] * 4, minutes_ago=11)
    _calls(seed, ["ok", "ok", "error", "error"], platform="x")
    assert _keys("fetch") == ["fetch:x"]


def _wait(minutes: int) -> None:
    with system_session() as db:
        for run in db.scalars(select(ResearchRun)):
            run.next_attempt_at = _now() - dt.timedelta(minutes=minutes)
        db.commit()


def test_queue_age_alert_and_resolve() -> None:
    seed = seed_tenant("A", "a@a.test")
    start_batch(seed, make_batch(seed, 2))
    _wait(119)
    assert _keys("queue") == []
    _wait(121)
    with system_session() as db:
        (firing,) = [
            f for f in alerts.check_rules(db, get_settings(), _now()) if f.key == "queue:age"
        ]
    assert firing.message.startswith(
        "Research queue is not draining: the oldest customer has waited 121 min"
    )
    assert firing.details == {"age_minutes": 121, "ready": 2, "running": 0}

    settings = get_settings()
    with system_session() as db:
        assert [a.key for a in alerts.evaluate(db, settings, notify=False)] == ["queue:age"]
        for run in db.scalars(select(ResearchRun)):
            run.status = "done"
        db.commit()
        assert [a.resolved_at is not None for a in alerts.evaluate(db, settings, notify=False)] == [
            True
        ]


def test_queue_age_ignores_paused_lists_and_retries_not_yet_due(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALERT_QUEUE_AGE_MINUTES", "10")
    seed = seed_tenant("A", "a@a.test")
    paused = make_batch(seed, 1)
    start_batch(seed, paused)
    _pause(seed, paused)
    _wait(60)
    assert _keys("queue") == []

    start_batch(seed, make_batch(seed, 1))
    with system_session() as db:  # the new run is in retry backoff, due in five minutes
        run = db.scalars(select(ResearchRun).where(ResearchRun.batch_id != paused)).one()
        run.next_attempt_at = _now() + dt.timedelta(minutes=5)
        db.commit()
    assert _keys("queue") == []
