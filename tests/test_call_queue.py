"""The call queue (home page): customers with a briefing, best fit first, per tenant."""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.db.session import system_session
from app.main import create_app
from app.models import Claim, Customer, Report, ResearchRun
from tests.factories import PASSWORD, Seed, add_customer, add_user, seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")


def _signed_in(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _briefed(seed: Seed, company: str, score: int | None, facts: int = 0) -> uuid.UUID:
    """A customer with a finished run, `facts` verified web facts and a report."""
    customer_id = add_customer(seed, company)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.priority_score = score
        customer.priority_parts = {
            "parts": [
                {"points": 15, "reason": "already sells lab-grown diamonds"},
                {"points": 10, "reason": "wholesaler: buys in volume"},
                {"points": 5, "reason": "website confirmed"},
            ]
        }
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer_id,
                          batch_id=customer.batch_id, status="done")  # fmt: skip
        db.add(run)
        db.flush()
        for n in range(facts):
            db.add(Claim(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer_id,
                         field="product", text=f"Fact {n}", status="verified",
                         basis="text"))  # fmt: skip
        db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer_id, version=1,
                      summary_claims=[], pitch={}, dropped={}))  # fmt: skip
        db.commit()
    return customer_id


def test_the_queue_puts_the_best_fit_first_and_says_why() -> None:
    seed = seed_tenant("A", "a@a.test")
    _briefed(seed, "Low Fit Jewels", 20)
    _briefed(seed, "Top Fit Diamonds", 80, facts=3)
    _briefed(seed, "Not Scored Yet", None)
    add_customer(seed, "No Briefing Co")  # not researched: not in the queue
    rep_email = "rep@a.test"
    add_user(seed, rep_email, "rep")

    page = _signed_in(rep_email).get("/queue").text

    order = [page.index(name) for name in ("Top Fit Diamonds", "Low Fit Jewels", "Not Scored Yet")]
    assert order == sorted(order)
    assert "No Briefing Co" not in page
    # The top reason only, beside what is only true of them (D106).
    assert "Already sells lab-grown diamonds" in page
    assert "Already sells lab-grown diamonds, wholesaler: buys in volume" not in page
    assert "3 verified facts" in page
    assert "Needs your decision" not in page  # staff only
    assert "Spend this month" not in page


def test_leads_see_what_waits_on_them_and_each_tenant_only_its_own() -> None:
    seed = seed_tenant("A", "a@a.test")
    other = seed_tenant("B", "b@b.test")
    _briefed(seed, "Ours Jewellers", 50)
    _briefed(other, "Theirs Jewellers", 90)
    waiting = add_customer(seed, "Maybe Gems")
    with system_session() as db:
        customer = db.get(Customer, waiting)
        assert customer is not None
        customer.website_status = "review"
        customer.website_confidence = 0.5
        db.commit()

    page = _signed_in(seed.admin_email).get("/queue").text

    assert "Ours Jewellers" in page
    assert "Theirs Jewellers" not in page
    assert "Needs your decision" in page
    assert "Maybe Gems" in page
    assert "50% match" in page
    assert "Spend this month" not in page  # on the dashboard and Costs (D106)


def test_an_empty_queue_points_leads_to_an_upload() -> None:
    seed = seed_tenant("A", "a@a.test")
    page = _signed_in(seed.admin_email).get("/queue").text
    assert "No briefings yet" in page
    assert 'href="/batches#upload"' in page
