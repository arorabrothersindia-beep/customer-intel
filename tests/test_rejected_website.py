"""Facts come only from the confirmed website; a site a person rejected is never used, and the
briefing then rests on our records."""

import datetime as dt
import uuid
from collections import Counter

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.session import system_session
from app.models import Customer, ResearchRun, SocialAccount, Source, User
from app.research.analyze import load_docs
from app.research.pipeline import (
    REJECTED_SITE_GAP,
    WEBSITE_ADAPTER,
    Step,
    StepContext,
    StepResult,
    website_step,
)
from app.research.review import resolve_website_review
from app.research.steps import DEFAULT_STEPS
from tests.factories import seed_tenant
from tests.test_research_queue import NoFetch, drain_steps, make_batch, start_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def _page(customer: Customer, url: str) -> Source:
    return Source(
        tenant_id=customer.tenant_id, customer_id=customer.id, url=url, final_url=url,
        fetched_at=dt.datetime.now(dt.UTC), http_status=200, content_type="text/html",
        content_hash=uuid.uuid4().hex, raw=b"<p>x</p>", title="x", text=f"Text from {url}",
        adapter=WEBSITE_ADAPTER,
    )  # fmt: skip


def _setup(status: str, source: str | None) -> tuple[uuid.UUID, uuid.UUID]:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    with system_session() as db:
        db.execute(
            update(Customer).values(
                website_status=status, website_source=source,
                resolved_website="https://www.right-jewels.com/" if status == "confirmed" else None,
            )
        )  # fmt: skip
        customer = db.scalars(select(Customer)).one()
        db.add_all([
            _page(customer, "https://right-jewels.com/about"),
            _page(customer, "https://wrong-jewels.com/"),  # stored while trying a bad guess
        ])  # fmt: skip
        db.commit()
        run = db.scalars(select(ResearchRun)).one()
        return customer.id, run.id


def _ctx(db: Session, customer_id: uuid.UUID, run_id: uuid.UUID) -> StepContext:
    run, customer = db.get(ResearchRun, run_id), db.get(Customer, customer_id)
    assert run is not None
    assert customer is not None
    return StepContext(db, run, customer, NoFetch(), get_settings())


def test_only_pages_of_the_confirmed_site_are_analysed() -> None:
    customer_id, run_id = _setup("confirmed", "email")
    with system_session() as db:
        docs = load_docs(_ctx(db, customer_id, run_id))
    assert [d.label for d in docs] == ["https://right-jewels.com/about"]


def test_a_rejected_site_gives_no_facts_but_the_run_goes_on() -> None:
    customer_id, run_id = _setup("rejected", "manual")
    with system_session() as db:
        ctx = _ctx(db, customer_id, run_id)
        assert load_docs(ctx) == []
        result = website_step(ctx)
    assert result.stop_with is None  # the briefing rests on our records, as with no site found
    assert result.gaps == [REJECTED_SITE_GAP]


def _account(customer_id: uuid.UUID, tenant_id: uuid.UUID, handle: str, via: str) -> SocialAccount:
    return SocialAccount(
        tenant_id=tenant_id, customer_id=customer_id, platform="instagram", handle=handle,
        url=f"https://www.instagram.com/{handle}/", match_score=0.9, status="accepted",
        discovered_via=via, account_type="business",
    )  # fmt: skip


def test_rejecting_a_site_in_review_rebuilds_the_briefing_without_it() -> None:
    customer_id, run_id = _setup("confirmed", "email")
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        run = db.get(ResearchRun, run_id)
        assert customer is not None
        assert run is not None
        run.status, run.step = "partial", "priority"  # briefed from the site, then found wrong
        db.add_all([
            _account(customer_id, customer.tenant_id, "wrongjewels", "placement"),
            _account(customer_id, customer.tenant_id, "rightjewels", "manual"),
        ])  # fmt: skip
        db.commit()
        user_id = db.scalar(select(User.id))
        assert user_id is not None

        resolve_website_review(
            db, customer=customer, action="reject", url=None, user_id=user_id, ip=None
        )
        db.commit()

    counter: Counter[str] = Counter()

    def make(name: str) -> Step:
        def step(ctx: StepContext) -> StepResult:
            counter[name] += 1
            return StepResult()

        return (name, step)

    drain_steps([make(name) for name, _ in DEFAULT_STEPS])
    # Everything after the website step runs again: no crawl or profiles, a record-only brief.
    assert set(counter) == {name for name, _ in DEFAULT_STEPS} - {"website"}
    with system_session() as db:
        statuses = {a.handle: a.status for a in db.scalars(select(SocialAccount))}
        run = db.get(ResearchRun, run_id)
        assert run is not None
        assert run.status == "done"
    assert statuses == {"wrongjewels": "rejected", "rightjewels": "accepted"}
