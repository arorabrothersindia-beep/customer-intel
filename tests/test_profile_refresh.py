"""Monthly refresh: customers with accepted profiles get new posts and a fresh briefing once
their research is a month old; only platforms this server can collect from count."""

import datetime as dt
import uuid
from collections import Counter
from typing import cast

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session
from app.models import AuditLog, Customer, ResearchRun, SocialAccount
from app.research.refresh import REFRESH_ACTION, refresh_due_profiles
from app.sources.base import Adapter
from tests.factories import seed_tenant
from tests.test_research_queue import counting_steps, drain_steps, make_batch, start_batch

pytestmark = pytest.mark.usefixtures("db_clean")

NOW = dt.datetime.now(dt.UTC)
SOURCES = cast(dict[str, list[Adapter]], {"instagram": [object()], "facebook": []})


def _setup(cases: list[tuple[str | None, int]]) -> list[uuid.UUID]:
    """One customer per case: (platform of an accepted profile or None, days since research)."""
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, len(cases))
    start_batch(seed, batch_id)
    drain_steps(counting_steps(Counter()))
    with system_session() as db:
        customers = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        for customer, (platform, days) in zip(customers, cases, strict=True):
            run = db.scalars(
                select(ResearchRun).where(ResearchRun.customer_id == customer.id)
            ).one()
            run.finished_at = NOW - dt.timedelta(days=days)
            if platform:
                db.add(SocialAccount(
                    tenant_id=customer.tenant_id, customer_id=customer.id, platform=platform,
                    handle=f"h{customer.source_row}", url=f"https://{platform}.com/h/",
                    match_score=0.9, status="accepted", discovered_via="same_as",
                    account_type="business",
                ))  # fmt: skip
        db.commit()
        return [c.id for c in customers]


def _states(ids: list[uuid.UUID]) -> list[tuple[str, str | None]]:
    with system_session() as db:
        runs = {r.customer_id: r for r in db.scalars(select(ResearchRun))}
        return [(runs[i].status, runs[i].step) for i in ids]


def test_only_month_old_customers_with_a_collectable_profile_are_refreshed() -> None:
    ids = _setup([("instagram", 40), ("instagram", 5), ("facebook", 40), (None, 40)])

    with system_session() as db:
        assert refresh_due_profiles(db, get_settings(), SOURCES, now=NOW) == 1
        db.commit()

    assert _states(ids) == [
        ("queued", "social"),  # collected again, then analysis and briefing
        ("done", "two"),  # researched 5 days ago: not due
        ("done", "two"),  # Facebook has no collector here
        ("done", "two"),  # no accepted profile
    ]
    with system_session() as db:
        audit = db.scalars(select(AuditLog).where(AuditLog.action == REFRESH_ACTION)).one()
    assert audit.user_id is None  # the worker's schedule, not a person


def test_the_refresh_is_capped_per_day_and_can_be_switched_off() -> None:
    ids = _setup([("instagram", 40), ("instagram", 60)])
    settings = get_settings()

    with system_session() as db:
        off = settings.model_copy(update={"social_auto_refresh": False})
        assert refresh_due_profiles(db, off, SOURCES, now=NOW) == 0
        one = settings.model_copy(update={"social_refresh_per_day": 1})
        assert refresh_due_profiles(db, one, SOURCES, now=NOW) == 1
        db.commit()

    assert sorted(_states(ids)) == [("done", "two"), ("queued", "social")]
