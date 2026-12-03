"""The dashboard (D68, D117): one search, and nothing under it until a company was searched for
(D123, D127)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import audit
from app.db.session import system_session
from app.main import create_app
from app.models import Customer, LLMCall, Report, ResearchRun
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


def test_the_page_never_shows_private_detail() -> None:
    seed = seed_tenant("A", "a@a.test")
    ready, *_ = _seed(seed)
    add_snapshot(seed, ready.id, changes=[STORE_CHANGE])

    page = _signed_in(seed.admin_email).get("/dashboard")

    assert page.status_code == 200
    text = page.text
    assert "203.0.113.9" not in text  # IP addresses stay in the audit log
    assert "viewed" not in text  # contact views are not research activity


def test_a_new_account_sees_an_empty_dashboard_that_says_what_to_do() -> None:
    seed = seed_tenant("A", "a@a.test")

    text = _signed_in(seed.admin_email).get("/dashboard").text

    assert "Company intelligence" in text
    assert "kpi-value" not in text


def test_only_the_search_until_a_company_is_searched_for() -> None:
    """D127: Luke asked for the four figures to go too."""
    seed = seed_tenant("A", "a@a.test")
    ready, *_ = _seed(seed)
    add_snapshot(seed, ready.id, data={"business_types": ["Retailer"], "categories": ["Bridal"]})
    client = _signed_in(seed.admin_email)
    text = client.get("/dashboard").text
    main = text[text.index('id="dash-title"') :]
    for gone in ("Total companies researched", "Successfully researched", "Pending research",
                 "Failed research jobs", "kpi", "Call these first", "Fit strength",
                 "Types of business", "What they sell", "Recent research activity", "Co 0",
                 "company-result"):  # fmt: skip
        assert gone not in main, gone
    shown = client.get(f"/dashboard?company={ready.id}").text
    assert shown.index('id="dash-title"') < shown.index('id="company"')  # under the search
    assert "kpi-value" not in shown


def test_the_dashboard_says_when_the_ai_service_stopped_answering() -> None:
    seed = seed_tenant("A", "a@a.test")
    other = seed_tenant("B", "b@b.test")
    client = _signed_in(seed.admin_email)

    def call(owner: Seed, status: str, provider: str = "anthropic") -> None:
        with system_session() as db:
            db.add(LLMCall(tenant_id=owner.tenant_id, task="pitch", provider=provider,
                           model="m", prompt_version="v", input_tokens=0, output_tokens=0,
                           cache_read_tokens=0, cache_write_tokens=0, cost_inr=0, latency_ms=1,
                           status=status))  # fmt: skip
            db.commit()

    def warned() -> bool:
        return "The AI service isn" in client.get("/dashboard").text

    for _ in range(3):
        call(other, "error")  # another account's failures say nothing about this one
    call(seed, "ok")
    call(seed, "error")
    call(seed, "error")
    assert not warned()
    call(seed, "ok", provider="ollama")  # the local model answering is not the service
    call(seed, "error")
    assert warned()
    call(seed, "ok")
    assert not warned()
