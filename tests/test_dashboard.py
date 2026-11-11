"""The dashboard (D68): real figures only, charts that add up, activity without private detail."""

import datetime as dt
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import audit
from app.db.session import system_session, tenant_session
from app.main import create_app
from app.models import Customer, Report, ResearchRun, SocialAccount
from app.web.dashboard import fit_chart, load_dashboard, nice_ceiling, recent_activity, spend_chart
from tests.factories import PASSWORD, Seed, seed_tenant
from tests.test_research_queue import make_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def _signed_in(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _seed(seed: Seed) -> None:
    batch_id = make_batch(seed, 3)
    with system_session() as db:
        ready, no_site, unsure = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        ready.website_status, ready.priority_score = "confirmed", 72
        no_site.website_status, no_site.priority_score = "missing", 25
        unsure.website_status, unsure.resolved_website = "review", "https://unsure.test"
        for customer in (ready, no_site):
            run = ResearchRun(
                tenant_id=seed.tenant_id,
                customer_id=customer.id,
                batch_id=batch_id,
                status="partial",
                step="priority",
            )
            db.add(run)
            db.flush()
            db.add(
                Report(
                    tenant_id=seed.tenant_id,
                    run_id=run.id,
                    customer_id=customer.id,
                    version=1,
                    summary_claims=[],
                    pitch={},
                    dropped={},
                )
            )
        db.add(
            SocialAccount(
                tenant_id=seed.tenant_id,
                customer_id=ready.id,
                platform="instagram",
                handle="ready_co",
                url="https://www.instagram.com/ready_co/",
                match_score=0.6,
                status="review",
                discovered_via="placement",
                account_type="business",
            )
        )
        for _ in range(2):
            audit.record(
                db,
                tenant_id=seed.tenant_id,
                user_id=seed.admin_id,
                action="profile.accepted",
                target="x",
                ip="203.0.113.9",
            )
        audit.record(
            db,
            tenant_id=seed.tenant_id,
            user_id=seed.admin_id,
            action="pii.viewed",
            target="x",
            ip="203.0.113.9",
        )
        db.commit()


def test_figures_come_from_the_accounts_own_data() -> None:
    seed = seed_tenant("A", "a@a.test")
    _seed(seed)
    seed_tenant("Other", "o@o.test")  # another account's data never counts

    with tenant_session(seed.tenant_id) as db:
        d = load_dashboard(db, seed.tenant_id)

    assert (d.customers, d.ready, d.briefings_recent) == (3, 2, 2)
    assert d.waiting == 2  # one website to confirm, one profile to check
    assert d.websites == {"confirmed": 1, "missing": 1, "review": 1}
    assert sum(int(v) for _, v in d.fit.rows) == d.ready
    assert d.strong == 1
    tasks = {t.label: t for t in d.tasks}
    assert (tasks["Websites to confirm"].count, tasks["Websites to confirm"].href) == (
        1,
        "/review/websites",
    )
    assert tasks["Social profiles to check"].count == 1
    assert tasks["Failed research"].tone == "done"
    assert tasks["Customers without a website"].tone == "optional"
    # Newest first, runs merged, the person by name; sign-ins and contact views left out.
    assert [a.text for a in d.activity] == [
        "a accepted 2 social profiles",
        "The tool added a team member",
    ]


def test_the_page_shows_the_numbers_and_never_private_detail() -> None:
    seed = seed_tenant("A", "a@a.test")
    _seed(seed)

    page = _signed_in(seed.admin_email).get("/dashboard")

    assert page.status_code == 200
    text = page.text
    assert '<b class="kpi-value">3</b>' in text
    assert "accepted 2 social profiles" in text
    assert "203.0.113.9" not in text  # IP addresses stay in the audit log
    assert "viewed" not in text  # contact views are not activity for the team
    assert 'role="img" aria-label="Customers by fit score' in text
    assert 'href="/review/websites"' in text


def test_a_new_account_sees_nothing_waiting() -> None:
    seed = seed_tenant("A", "a@a.test")

    text = _signed_in(seed.admin_email).get("/dashboard").text

    assert "Upload a customer list to start." in text
    assert "Nothing urgent" in text
    assert "To do" not in text
    assert "Research overview" not in text  # no list yet


def test_a_review_session_reads_as_one_line() -> None:
    seed = seed_tenant("A", "a@a.test")
    with system_session() as db:
        for action in (
            "profile.accepted",
            "profile.rejected",
            "profile.accepted",
            "website.confirm",
        ):
            audit.record(
                db, tenant_id=seed.tenant_id, user_id=seed.admin_id, action=action, target="x"
            )
        db.commit()
    with tenant_session(seed.tenant_id) as db:
        lines = [a.text for a in recent_activity(db, seed.tenant_id, limit=8)]
    # One transaction, one timestamp: compare as a set.
    assert set(lines[:2]) == {
        "a confirmed 1 website",
        "a accepted 2 and rejected 1 social profiles",
    }


def test_fit_buckets_add_up_and_strong_fits_are_green() -> None:
    chart, strong = fit_chart([5, 19, 20, 59, 60, 79, 80, 100, None])
    assert [n for _, n in chart.rows] == ["2", "1", "1", "2", "2"]
    # Ranges in words, never a dash (DESIGN.md).
    names = [name for _, name in chart.x_labels]
    assert names == ["0 to 19", "20 to 39", "40 to 59", "60 to 79", "80 to 100"]
    assert strong == 4
    assert [b.tone for b in chart.bars] == ["accent", "accent", "accent", "positive", "positive"]
    assert all(b.y + b.h == pytest.approx(170) for b in chart.bars)


def test_axis_tops_are_round_numbers() -> None:
    assert [nice_ceiling(v) for v in (0, 2, 42, 30.78, 0.4, 114)] == [3, 3, 45, 45, 0.45, 150]


def test_spend_days_without_spend_still_show_as_a_stub() -> None:
    start = dt.date(2026, 11, 1)
    days = [(start + dt.timedelta(days=i), Decimal(v)) for i, v in enumerate(["0", "12.5", "0"])]
    chart = spend_chart(days)
    assert [b.tone for b in chart.bars] == ["empty", "accent", "empty"]
    assert chart.rows[1] == ("2 Nov", "₹12.50")
    assert "highest ₹12.50 on 2 Nov" in chart.label
