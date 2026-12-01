"""The dashboard (D68, redesigned in D117): real research figures only, each from the
account's own data, and the latest research activity without private detail."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import audit
from app.db.session import system_session, tenant_session
from app.main import create_app
from app.models import Customer, Report, ResearchRun
from app.web.dashboard import fit_bands, load_dashboard, recent_research
from tests.factories import PASSWORD, Seed, seed_tenant
from tests.test_research_queue import make_batch
from tests.test_spec_reshape import STORE_CHANGE, add_snapshot

pytestmark = pytest.mark.usefixtures("db_clean")


def _signed_in(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _seed(seed: Seed) -> list[Customer]:
    """Four companies: one researched with a briefing, one running, one failed, one not
    started yet."""
    batch_id = make_batch(seed, 4)
    with system_session() as db:
        ready, running, failed, fresh = db.scalars(
            select(Customer).where(Customer.batch_id == batch_id).order_by(Customer.source_row)
        ).all()
        for customer, status in ((ready, "partial"), (running, "running"), (failed, "failed")):
            run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id,
                              batch_id=batch_id, status=status, step="crawl")  # fmt: skip
            db.add(run)
            db.flush()
            if customer is ready:
                db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer.id,
                              version=1, summary_claims=[], pitch={}, dropped={}))  # fmt: skip
        audit.record(db, tenant_id=seed.tenant_id, user_id=seed.admin_id, action="pii.viewed",
                     target=str(ready.id), ip="203.0.113.9")  # fmt: skip
        db.commit()
        return [ready, running, failed, fresh]


def test_figures_come_from_the_accounts_own_data() -> None:
    seed = seed_tenant("A", "a@a.test")
    ready, *_ = _seed(seed)
    add_snapshot(seed, ready.id, days_ago=3, changes=[STORE_CHANGE], requested_by=seed.admin_id)
    add_snapshot(seed, ready.id, days_ago=45, changes=[STORE_CHANGE])  # outside 30 days
    other = seed_tenant("Other", "o@o.test")
    _seed(other)  # another account's data never counts

    with tenant_session(seed.tenant_id) as db:
        d = load_dashboard(db, seed.tenant_id)

    assert (d.researched, d.succeeded, d.pending, d.failed) == (3, 1, 1, 1)
    # Runs on their way or stopped, and finished passes, newest first.
    assert [a.status for a in d.activity][:2] in (["running", "failed"], ["failed", "running"])
    assert [a.who for a in d.activity if a.who] == ["a", "Automatic"]
    assert all(a.company.startswith("Co ") for a in d.activity)


def test_the_page_shows_the_numbers_and_never_private_detail() -> None:
    seed = seed_tenant("A", "a@a.test")
    ready, *_ = _seed(seed)
    add_snapshot(seed, ready.id, changes=[STORE_CHANGE])

    page = _signed_in(seed.admin_email).get("/dashboard")

    assert page.status_code == 200
    text = page.text
    assert '<b class="kpi-value">3</b>' in text  # companies researched
    assert f'href="/customers/{ready.id}/report">Co 0</a>' in text
    assert "203.0.113.9" not in text  # IP addresses stay in the audit log
    assert "viewed" not in text  # contact views are not research activity


def test_a_new_account_sees_an_empty_dashboard_that_says_what_to_do() -> None:
    seed = seed_tenant("A", "a@a.test")

    text = _signed_in(seed.admin_email).get("/dashboard").text

    assert "Company intelligence" in text
    assert "No research yet" in text
    assert text.count('<b class="kpi-value">0</b>') == 4


def test_activity_is_capped_and_newest_first() -> None:
    seed = seed_tenant("A", "a@a.test")
    ready, *_ = _seed(seed)
    for days in range(10):
        add_snapshot(seed, ready.id, days_ago=days + 1)
    with tenant_session(seed.tenant_id) as db:
        rows = recent_research(db, seed.tenant_id, limit=5)
    assert len(rows) == 5
    assert rows == sorted(rows, key=lambda a: a.at, reverse=True)
    assert rows[0].at > dt.datetime.now(dt.UTC) - dt.timedelta(days=2)


def test_the_colour_panels_count_the_accounts_own_companies() -> None:
    seed = seed_tenant("A", "a@a.test")
    ready, running, *_ = _seed(seed)
    with system_session() as db:
        for customer_id, score in ((ready.id, 72), (running.id, 95)):
            customer = db.get(Customer, customer_id)
            assert customer is not None
            customer.priority_score = score
        db.commit()
    add_snapshot(seed, ready.id, days_ago=9, data={"business_types": ["Manufacturer"]})
    add_snapshot(seed, ready.id, data={"business_types": ["Wholesaler", "Online store"],
                                       "categories": ["Bridal", "Wholesale"]})  # fmt: skip
    other = seed_tenant("Other", "o@o.test")
    theirs, *_ = _seed(other)
    add_snapshot(other, theirs.id, data={"business_types": ["Designer brand"]})

    with tenant_session(seed.tenant_id) as db:
        d = load_dashboard(db, seed.tenant_id)
    assert [p.score for p in d.prospects] == [72]  # the 95 has no briefing to read yet
    assert (d.scored, d.strong) == (1, 1)
    assert {k.label for k in d.kinds} == {"Wholesaler", "Online store"}  # the newest pass only
    assert [p.label for p in d.products] == ["Bridal"]  # how they trade is not a product

    text = _signed_in(seed.admin_email).get("/dashboard").text
    for heading in ("Call these first", "Fit strength", "Types of business", "What they sell"):
        assert heading in text
    assert "Designer brand" not in text


def test_an_opted_out_company_is_never_one_to_call() -> None:
    seed = seed_tenant("A", "a@a.test")
    ready, *_ = _seed(seed)
    with system_session() as db:
        customer = db.get(Customer, ready.id)
        assert customer is not None
        customer.priority_score, customer.suppressed = 90, True
        db.commit()
    with tenant_session(seed.tenant_id) as db:
        assert load_dashboard(db, seed.tenant_id).prospects == []


def test_fit_bands_cover_every_score_once() -> None:
    bands = fit_bands([0, 39, 40, 59, 60, 79, 80, 100])
    assert [b.count for b in bands] == [2, 2, 2, 2]
    assert [b.start for b in bands] == [0, 25, 50, 75]
    assert all(b.count == 0 for b in fit_bands([]))


def test_logging_out_asks_first() -> None:
    seed = seed_tenant("A", "a@a.test")
    text = _signed_in(seed.admin_email).get("/dashboard").text
    assert text.count('action="/logout"') == 2  # the sidebar and the account menu
    assert text.count('data-confirm="Are you sure you want to log out?"') == 2
