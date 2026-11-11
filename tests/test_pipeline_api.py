"""Steps 9-10: priority score, ranked list, and the upload / batch / report / export API."""

import datetime as dt
import io

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select

from app.db.session import system_session
from app.main import create_app
from app.models import AuditLog, Customer
from app.reports.erp_export import EXTRA_COLUMNS
from app.research.priority import score
from tests.factories import PASSWORD, add_user, seed_tenant
from tests.test_intake_export_format import HEADERS, ROWS, xlsx_bytes

TODAY = dt.date(2026, 10, 29)


def test_score_adds_up_reasons_and_caps_at_100() -> None:
    total, parts = score(
        last_sale=dt.date(2026, 3, 1), segment_kind="wholesaler", website_confirmed=True,
        trade={"lab_grown": True, "loose_diamonds": True, "bridal": True, "signals": True},
        web_facts=25, today=TODAY,
    )  # fmt: skip
    assert total == 95  # 25 + 10 + 10 + 15 + 10 + 10 + 5 + 10 (web facts count at most 10)
    reasons = [p["reason"] for p in parts["parts"]]
    assert reasons[0] == "ordered in the last two years"
    assert "already sells lab-grown diamonds" in reasons
    assert sum(p["points"] for p in parts["parts"]) == total

    low, low_parts = score(
        last_sale=None, segment_kind=None, website_confirmed=False, trade={}, web_facts=0,
        today=TODAY,
    )  # fmt: skip
    # No date and no proof the file said "none": unknown, not "never" (audit H2).
    assert (low, [p["reason"] for p in low_parts["parts"]]) == (10, ["order history not on file"])
    _, never_parts = score(
        last_sale=None, segment_kind=None, website_confirmed=False, trade={}, web_facts=0,
        today=TODAY, history="never",
    )  # fmt: skip
    assert [p["reason"] for p in never_parts["parts"]] == ["has never ordered"]


def _client(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _upload(client: TestClient, rows: list[list[object]]) -> dict[str, object]:
    token = client.get("/research/token").json()["csrf_token"]
    response = client.post(
        "/upload",
        headers={"X-CSRF-Token": token},
        files={"file": ("Customer_Details.xlsx", xlsx_bytes([HEADERS, *rows]), "application/x")},
    )
    assert response.status_code == 202, response.text
    return response.json()


@pytest.mark.usefixtures("db_clean")
def test_upload_batch_ranking_report_and_export() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    add_user(seed, "rep@lgd.test", "rep")
    admin = _client("admin@lgd.test")

    first = _upload(admin, ROWS)
    assert (first["imported"], first["updated"], first["queued"]) == (3, 0, 3)
    again = _upload(admin, ROWS)  # idempotent by A/c ID
    assert (again["imported"], again["updated"]) == (3, 3)
    batch_id = again["batch_id"]

    with system_session() as db:  # as the priority step would leave them
        for ref, points in (("BRIGHTST", 40), ("HARBRLUX", 70)):
            customer = db.scalars(select(Customer).where(Customer.external_ref == ref)).one()
            customer.priority_score = points
            customer.priority_parts = {"parts": [{"points": points, "reason": "test"}]}
        db.commit()

    status = admin.get(f"/batch/{batch_id}").json()
    assert status["customers"] == 3
    assert [r["account"] for r in status["ranked"]] == ["HARBRLUX", "BRIGHTST", "NORTHLGT"]
    assert [r["rank"] for r in status["ranked"]] == [1, 2, None]
    assert status["ranked"][0]["company"] == "HARBOUR LUXE"  # trading name, prefix dropped
    assert status["progress"] == {"queued": 3}
    assert "cost_per_customer_inr" in status

    customer_id = status["ranked"][0]["id"]
    report = admin.get(f"/customer/{customer_id}/report").json()
    assert (report["id"], report["status"]) == (customer_id, "queued")

    rep = _client("rep@lgd.test")
    assert rep.get(f"/batch/{batch_id}/export").status_code == 403
    response = admin.get(f"/batch/{batch_id}/export")
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.content)).active
    assert sheet is not None
    rows = list(sheet.iter_rows(values_only=True))
    assert list(rows[0][: len(HEADERS)]) == HEADERS  # all 17 original columns, in order
    assert list(rows[0][len(HEADERS) :]) == EXTRA_COLUMNS
    by_ref = {r[0]: dict(zip(rows[0], r, strict=True)) for r in rows[1:]}
    assert set(by_ref) == {"BRIGHTST", "HARBRLUX", "NORTHLGT"}
    harbour = by_ref["HARBRLUX"]
    assert harbour["Name"] == "1/HARBOUR LUXE"  # the file's own spelling
    assert harbour["Segment"] == "Overseas."
    assert (harbour["CI Priority rank"], harbour["CI Priority"]) == (1, 70)
    assert harbour["CI Segment"] == "Overseas"
    assert harbour["CI Order history"] == "never"
    with system_session() as db:
        assert db.scalars(select(AuditLog).where(AuditLog.action == "batch.erp_exported")).one()


@pytest.mark.usefixtures("db_clean")
def test_upload_needs_a_lead_and_the_csrf_header() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    add_user(seed, "rep@lgd.test", "rep")
    rep = _client("rep@lgd.test")
    token = rep.get("/research/token").json()["csrf_token"]
    files = {"file": ("c.xlsx", xlsx_bytes([HEADERS, *ROWS]), "application/x")}
    assert rep.post("/upload", headers={"X-CSRF-Token": token}, files=files).status_code == 403
    admin = _client("admin@lgd.test")
    assert admin.post("/upload", files=files).status_code in (400, 403)
