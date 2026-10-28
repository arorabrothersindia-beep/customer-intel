"""Facts come only from the confirmed website; a site a person rejected ends the research."""

import datetime as dt
import uuid

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.session import system_session
from app.models import Customer, ResearchRun, Source
from app.research.analyze import load_docs
from app.research.pipeline import WEBSITE_ADAPTER, StepContext, website_step
from tests.factories import seed_tenant
from tests.test_research_queue import NoFetch, make_batch, start_batch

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


def test_a_rejected_site_gives_no_facts_and_stops_the_run() -> None:
    customer_id, run_id = _setup("rejected", "manual")
    with system_session() as db:
        ctx = _ctx(db, customer_id, run_id)
        assert load_docs(ctx) == []
        result = website_step(ctx)
    assert result.stop_with == "partial"
    assert result.gaps == [
        "Website was rejected in Review; add the right one to research this customer"
    ]
