"""JSON research API: start one company or a CSV batch, read the result; jobs queue in the
background, writes need the session's CSRF token in a header, individuals are off by default."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session
from app.main import create_app
from app.models import AuditLog, Customer, ResearchRun
from app.pii.crypto import PiiCipher
from tests.factories import PASSWORD, add_user, seed_tenant
from tests.test_reports_e2e import (
    PitchModel,
    run_pipeline,
    save_profile_via_ui,
    seed_customer_with_claims,
)

pytestmark = pytest.mark.usefixtures("db_clean")


def _client(email: str) -> tuple[TestClient, dict[str, str]]:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    token = client.get("/research/token").json()["csrf_token"]
    return client, {"X-CSRF-Token": token}


def test_one_company_is_queued_and_readable_by_the_team_only() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    admin, headers = _client(seed.admin_email)

    body = {"company": "Brightstone Gems LLC", "country": "USA", "city": "New York"}
    assert admin.post("/research", json=body).status_code == 403  # no CSRF header
    started = admin.post("/research", json=body, headers=headers)
    assert started.status_code == 202
    data = started.json()
    assert data["queued"] is True
    assert data["status_url"] == f"/research/{data['id']}"
    with system_session() as db:
        assert db.scalars(select(ResearchRun)).one().status == "queued"  # the worker runs it

    result = admin.get(data["status_url"]).json()
    assert (result["company"], result["country"], result["status"]) == (
        "Brightstone Gems LLC", "US", "queued",
    )  # fmt: skip
    assert result["profile"]["products"] is None  # nothing researched yet: null, not a guess
    assert result["report"] is None

    rep, rep_headers = _client("rep@a.test")
    assert rep.get(data["status_url"]).status_code == 200  # reps read results
    assert rep.post("/research", json=body, headers=rep_headers).status_code == 403
    other = seed_tenant("B", "b@b.test")
    outsider, _ = _client(other.admin_email)
    assert outsider.get(data["status_url"]).status_code == 404
    assert admin.get(f"/research/{uuid.uuid4()}").status_code == 404


def test_a_csv_batch_is_imported_with_suggested_columns_and_queued() -> None:
    seed = seed_tenant("A", "a@a.test")
    admin, headers = _client(seed.admin_email)
    csv = b"Company,Country,Website\nAcme Gems,US,acmegems.test\nNorthlight Jewelers,US,\n"

    response = admin.post("/research/batch", files={"file": ("leads.csv", csv, "text/csv")},
                          headers=headers)  # fmt: skip

    assert response.status_code == 202
    data = response.json()
    assert (data["imported"], data["queued"]) == (2, 2)
    bad = admin.post("/research/batch", files={"file": ("x.txt", b"\x00\x01", "text/plain")},
                     headers=headers)  # fmt: skip
    assert bad.status_code == 400


def test_the_result_has_profile_facts_and_a_pitch_that_passes_the_audit(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    admin, _ = _client("admin@lgd.test")
    save_profile_via_ui(admin)
    run_pipeline(PitchModel())

    result = admin.get(f"/research/{customer_id}").json()

    report = result["report"]
    assert report["pitch_audit"] == []
    assert report["pitch"]["personal_points"]
    assert report["opportunities"][0]["product_ref"] == "LGD-SOL"
    assert all(f["evidence"] for f in report["facts"])
    assert result["profile"]["products"][0]["source_url"] == "https://acme-jewels.test"
    assert "Owner Secretname" not in str(result)  # contact details never leave the vault
    assert result["cost_inr"] != "0"


def test_individuals_are_not_researched_unless_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    seed = seed_tenant("A", "a@a.test")
    admin, headers = _client(seed.admin_email)
    person = b"Contact Person,E-mail\nJo Bloggs,jo@acmegems.com\n"

    off = admin.post("/research/batch", files={"file": ("p.csv", person, "text/csv")},
                     headers=headers).json()  # fmt: skip
    assert (off["imported"], off["queued"]) == (1, 0)

    monkeypatch.setenv("RESEARCH_INDIVIDUALS", "true")
    get_settings.cache_clear()
    try:
        on = admin.post("/research/batch", files={"file": ("p2.csv", person, "text/csv")},
                        headers=headers).json()  # fmt: skip
    finally:
        monkeypatch.delenv("RESEARCH_INDIVIDUALS")
        get_settings.cache_clear()
    assert on["queued"] == 1
    with system_session() as db:
        kinds = set(db.scalars(select(Customer.kind)))
        logged = db.scalars(select(AuditLog).where(AuditLog.action == "research.individual")).all()
    assert kinds == {"individual"}
    assert len(logged) == 1


def test_reps_get_no_spend_from_the_api() -> None:
    """Audit L2: spend is for leads and admins on every page, so the JSON API hides it too."""
    from tests.factories import add_customer

    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    customer_id = add_customer(seed, "Acme Jewels")
    rep, _ = _client("rep@a.test")
    admin, _ = _client("a@a.test")
    assert "cost_inr" not in rep.get(f"/research/{customer_id}").json()
    assert "cost_inr" in admin.get(f"/research/{customer_id}").json()
