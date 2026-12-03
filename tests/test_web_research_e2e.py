"""M2 end to end: start research in the UI, worker resolves websites against fake sites,
leads work the review queue, and research continues."""

import hashlib
import re
import uuid
from collections.abc import Iterable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session
from app.main import create_app
from app.models import AuditLog, Customer, ImportBatch, ResearchRun, Source
from app.worker import drain
from tests.factories import PASSWORD, Seed, add_user, seed_tenant
from tests.sitekit import Page, serve

pytestmark = pytest.mark.usefixtures("db_clean")

ACME = """<html><head><title>Acme Jewels | San Francisco</title>
<meta property="og:site_name" content="Acme Jewels"></head>
<body><h1>Acme Jewels</h1>
<p>Acme Jewels designs engagement rings in San Francisco.</p></body></html>"""
UNRELATED = "<title>Bob's Plumbing</title><p>Pipes and drains, 24/7.</p>"
PARKED = "<title>brightgems.test</title><p>This domain is for sale! Make an offer.</p>"


def _seed_batch(seed: Seed) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    rows = {
        "acme": (
            "Acme Jewels LLC",
            "acme jewels",
            "San Francisco",
            "https://acme-jewels.test",
            "acme-jewels.test",
        ),
        "plumber": ("Star Diamonds", "star diamonds", "London", None, "plumber.test"),
        "parked": ("Bright Gems", "bright gems", "Surat", None, "brightgems.test"),
        "nothing": ("Lone Jeweller", "lone jeweller", "Mumbai", None, None),
    }
    ids: dict[str, uuid.UUID] = {}
    with system_session() as db:
        batch = ImportBatch(
            tenant_id=seed.tenant_id,
            uploaded_by=seed.admin_id,
            file_name="f.csv",
            row_count=len(rows),
            status="imported",
        )
        db.add(batch)
        db.flush()
        for i, (key, (name, ckey, city, url, domain)) in enumerate(rows.items()):
            customer = Customer(
                tenant_id=seed.tenant_id,
                batch_id=batch.id,
                source_row=i + 2,
                kind="company",
                company_name=name,
                company_key=ckey,
                city=city,
                country="US",
                website_url=url,
                business_domain=domain,
                quality_score=70,
                status="ready",
            )
            db.add(customer)
            db.flush()
            ids[key] = customer.id
        db.commit()
        return batch.id, ids


def _client(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _csrf(client: TestClient, path: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def _research(client: TestClient, ids: Iterable[uuid.UUID]) -> Any:  # a Response
    """Research the customers from the Customers table's bulk bar, as a lead does."""
    return client.post(
        "/customers/bulk",
        data={"csrf_token": _csrf(client, "/customers"), "action": "research",
              "customer_ids": [str(i) for i in ids], "next": "/customers"},
    )  # fmt: skip


def _customer(customer_id: uuid.UUID) -> Customer:
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        return customer


def _run_status(customer_id: uuid.UUID) -> str:
    with system_session() as db:
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        return run.status


def _run_gaps(customer_id: uuid.UUID) -> list[str]:
    with system_session() as db:
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        return list(run.gaps.get("items", []))


def test_research_resolves_websites_and_review_queue_continues_runs() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    _batch_id, ids = _seed_batch(seed)
    lead = _client("admin@lgd.test")

    response = _research(lead, ids.values())
    assert response.status_code == 303
    assert response.headers["location"] == "/customers?done=queued&n=4"

    with serve() as (site, fetcher):
        site.html("acme-jewels.test", "/", ACME)
        site.html("plumber.test", "/", UNRELATED)
        site.html("brightgems.test", "/", PARKED)
        processed = drain(worker_id="w1", fetcher=fetcher, settings=get_settings())

    assert processed == 4
    acme = _customer(ids["acme"])
    assert (acme.website_status, acme.resolved_website) == ("confirmed", "http://acme-jewels.test")
    assert acme.website_confidence is not None
    assert acme.website_confidence >= 0.8
    # Website confirmed; the site links no social profiles, which is recorded as a gap.
    assert _run_status(ids["acme"]) == "partial"
    assert "No social profiles are linked from the website" in _run_gaps(ids["acme"])
    # The email domain is someone else's site (below 0.5): no website, and the run carries on
    # from ERP facts alone. The customer still waits in Review for a person to add the site.
    assert _customer(ids["plumber"]).website_status == "missing"
    assert _run_status(ids["plumber"]) == "partial"
    assert any("ERP facts only" in gap for gap in _run_gaps(ids["plumber"]))
    assert _customer(ids["parked"]).website_status == "rejected"
    assert _run_status(ids["parked"]) == "partial"
    assert _customer(ids["nothing"]).website_status == "missing"

    with system_session() as db:  # SI-1: immutable capture with hash
        source = db.scalars(select(Source).where(Source.customer_id == ids["acme"])).one()
    assert source.content_hash == hashlib.sha256(source.raw).hexdigest()
    assert source.final_url == "http://acme-jewels.test"
    assert source.title == "Acme Jewels | San Francisco"

    page = lead.get("/customers")
    assert "Website confirmed" in page.text
    assert "Domain is parked or for sale" in page.text

    review = lead.get("/review/websites")
    assert "Star Diamonds" in review.text
    assert "Lone Jeweller" in review.text
    assert "Acme Jewels LLC" not in review.text

    token = _csrf(lead, "/review/websites")
    bad = lead.post(
        f"/review/websites/{ids['plumber']}",
        data={"csrf_token": token, "action": "set_url", "url": "javascript:alert(1)"},
    )
    assert bad.status_code == 400
    ok = lead.post(
        f"/review/websites/{ids['plumber']}",
        data={"csrf_token": token, "action": "set_url", "url": "www.stardiamonds.test"},
    )
    assert ok.status_code == 303
    star = _customer(ids["plumber"])
    assert (star.website_status, star.website_source, star.resolved_website) == (
        "confirmed",
        "manual",
        "https://stardiamonds.test",
    )
    assert _run_status(ids["plumber"]) == "queued"

    with serve() as (_site, fetcher):
        drain(worker_id="w1", fetcher=fetcher, settings=get_settings())
    # Continued after the website step: the social step ran (the manual site does not exist).
    assert _run_status(ids["plumber"]) == "partial"
    assert "Confirmed website could not be fetched for social links" in _run_gaps(ids["plumber"])
    assert _customer(ids["plumber"]).resolved_website == "https://stardiamonds.test"  # kept

    with system_session() as db:
        actions = set(db.scalars(select(AuditLog.action)))
    assert {"research.queued_selected", "website.set_url"} <= actions


def test_controls_and_review_are_lead_only_and_tenant_scoped() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    add_user(seed, "rep@lgd.test", "rep")
    _batch_id, ids = _seed_batch(seed)
    with system_session() as db:
        customer = db.get(Customer, ids["plumber"])
        assert customer is not None
        customer.website_status = "review"
        db.commit()

    rep = _client("rep@lgd.test")
    assert _research(rep, ids.values()).status_code == 403
    # A rep reviews only the companies they searched themselves (D131): not this list's.
    assert "Star Diamonds" not in rep.get("/review/websites").text
    refused = rep.post(
        f"/review/websites/{ids['plumber']}",
        data={"csrf_token": _csrf(rep, "/review/websites"), "action": "reject"},
    )
    assert refused.status_code == 404

    seed_tenant("Other", "admin@other.test")
    intruder = _client("admin@other.test")
    assert "Star Diamonds" not in intruder.get("/review/websites").text
    response = intruder.post(
        f"/review/websites/{ids['plumber']}",
        data={"csrf_token": _csrf(intruder, "/review/websites"), "action": "reject"},
    )
    assert response.status_code == 404
    response = _research(intruder, ids.values())
    assert response.headers["location"] == "/customers?done=queued&n=0"  # none of theirs
    with system_session() as db:
        assert db.scalars(select(ResearchRun)).all() == []


def test_blocked_and_failed_fetches_become_gaps_not_crashes() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    _batch_id, ids = _seed_batch(seed)
    lead = _client("admin@lgd.test")
    assert _research(lead, ids.values()).status_code == 303

    # acme-jewels.test resolves to a private address; plumber.test errors; parked times out.
    dns = {"acme-jewels.test": ["10.0.0.9"], "www.acme-jewels.test": ["192.168.1.5"]}
    with serve(dns, timeout=1.0) as (site, fetcher):
        site.add("plumber.test", "/", Page(status=500))
        site.add("brightgems.test", "/", Page(body=b"slow", delay=3.0))
        drain(worker_id="w1", fetcher=fetcher, settings=get_settings())

    acme = _customer(ids["acme"])
    assert acme.website_status == "review"  # supplied site: a human should look
    assert acme.priority_score is not None  # ranked from its record while it waits in Review
    assert acme.website_signals is not None
    assert {a["error"] for a in acme.website_signals["attempts"]} >= {"blocked address"}
    assert _customer(ids["plumber"]).website_status == "rejected"
    assert _customer(ids["parked"]).website_status == "rejected"
    with system_session() as db:
        statuses = {r.status for r in db.scalars(select(ResearchRun))}
    assert "failed" not in statuses
