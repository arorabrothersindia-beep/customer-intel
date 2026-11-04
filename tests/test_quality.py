"""Feedback loop (D73): a person's Review decision keeps what the machine had decided, and the
quality page counts how often people agree with it."""

from typing import Literal

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import AuditLog, Customer, SocialAccount
from app.ops import quality
from app.research.review import resolve_website_review
from app.social.review import decide_profile
from tests.factories import add_user, seed_tenant
from tests.test_calls import signed_in
from tests.test_research_queue import make_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def _found(customer: Customer, host: str) -> None:
    """The machine's own outcome: a search hit waiting in Review."""
    customer.website_status, customer.website_source = "review", "search"
    customer.resolved_website, customer.website_confidence = f"https://{host}/", 0.7


def test_review_decisions_keep_the_machines_answer_and_feed_the_quality_page() -> None:
    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 3)
    with system_session() as db:
        kept, corrected, rejected = db.scalars(select(Customer).order_by(Customer.source_row))
        for customer, host in (
            (kept, "kept.test"),
            (corrected, "wrong.test"),
            (rejected, "x.test"),
        ):
            _found(customer, host)
        account = SocialAccount(
            tenant_id=seed.tenant_id, customer_id=kept.id, platform="instagram", handle="kept",
            url="https://www.instagram.com/kept/", status="review", match_score=0.65,
            discovered_via="website",
        )  # fmt: skip
        db.add(account)
        db.flush()
        cases: list[tuple[Customer, Literal["confirm", "reject", "set_url"], str | None]] = [
            (kept, "confirm", None),
            (corrected, "set_url", "https://right.test"),
            (rejected, "reject", None),
        ]
        for customer, action, url in cases:
            resolve_website_review(
                db, customer=customer, action=action, url=url, user_id=seed.admin_id, ip=None
            )
        decide_profile(db, account=account, action="reject", user_id=seed.admin_id, ip=None)
        db.commit()

        details = {
            a.action: a.details
            for a in db.scalars(select(AuditLog).where(AuditLog.target.is_not(None)))
        }
        assert details["website.set_url"]["machine"] == {
            "status": "review", "source": "search", "confidence": 0.7, "host": "wrong.test",
        }  # fmt: skip
        assert details["website.set_url"]["host"] == "right.test"
        assert details["profile.rejected"]["machine"] == {"status": "review", "score": 0.65}

        q = quality.report(db, days=30)
    assert (q.website_kept, q.website_corrected, q.website_rejected) == (1, 1, 1)
    assert q.website_agreement == pytest.approx(1 / 3)
    assert (q.profile_accepted, q.profile_rejected) == (0, 1)


def test_the_quality_page_is_for_admins() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    page = signed_in(seed.admin_email).get("/admin/quality?days=90")
    assert page.status_code == 200
    assert "Research quality" in page.text
    assert 'href="/admin/quality"' in page.text  # in the Admin group of the sidebar
    assert signed_in("rep@a.test").get("/admin/quality").status_code == 403
