"""M1 end-to-end: sign in, create a lead, upload, map, import, review duplicates, export."""

import csv
import io
import logging
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.db.session import get_engine, system_session
from app.main import create_app
from app.models import AuditLog, Customer, DuplicateCandidate, ImportBatch, MappingTemplate
from tests.factories import PASSWORD, add_user, seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")

# Contact values that must never leave the vault in plaintext.
SECRET_CONTACTS = [
    "priya.secret@shreeganesh.in",
    "+919812345678",
    "Priya Contactname",
    "42 Hidden Street",
    "+14155552671",
    "Jane Privateperson",
]

UPLOAD = (
    "Cust ID,Company Name,Contact Person,Mobile,E-mail,Address,City,Country,Website\n"
    "C1,Shree Ganesh Jewellers Pvt Ltd,Priya Contactname,098123 45678,"
    "priya.secret@shreeganesh.in,42 Hidden Street,Surat,India,\n"
    "C2,Shree Ganesh Jewellers,,,,,Surat,IN,shreeganesh.in\n"
    "C3,Acme Jewels LLC,Jane Privateperson,(415) 555-2671,jane.private@gmail.com,,"
    "San Francisco,USA,\n"
    "C4,,,,,,,India,\n"
    ",,Solo Trader,,solo@gmail.com,,Mumbai,India,\n"
)


def _client() -> TestClient:
    return TestClient(create_app(), follow_redirects=False)


def _login(client: TestClient, email: str) -> None:
    response = client.post("/login", data={"email": email, "password": PASSWORD})
    assert response.status_code == 303, response.text


def _csrf(client: TestClient, path: str) -> str:
    page = client.get(path)
    assert page.status_code == 200, page.text
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match
    return match.group(1)


def _upload_and_import(client: TestClient) -> str:
    token = _csrf(client, "/batches")
    response = client.post(
        "/batches",
        data={"csrf_token": token},
        files={"file": ("customers.csv", UPLOAD.encode(), "text/csv")},
    )
    assert response.status_code == 303, response.text
    mapping_url = response.headers["location"]
    batch_id = mapping_url.split("/")[2]

    page = client.get(mapping_url)
    assert page.status_code == 200
    assert 'value="company_name" selected' in page.text
    columns = re.findall(r'<select name="(col_\d+)"', page.text)
    chosen = dict(re.findall(r'<select name="(col_\d+)".*?value="(\w+)" selected', page.text, re.S))
    form = {col: chosen.get(col, "") for col in columns}
    form |= {"csrf_token": token, "template_name": "CRM export"}
    response = client.post(mapping_url, data=form)
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/batches/{batch_id}?done=imported"
    return batch_id


def test_unauthenticated_pages_redirect_to_login() -> None:
    response = _client().get("/batches")

    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fbatches"


def test_lead_imports_reviews_and_exports(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    seed = seed_tenant("LGD", "admin@lgd.test")
    admin = _client()
    _login(admin, "admin@lgd.test")
    response = admin.post(
        "/admin/users",
        data={
            "csrf_token": _csrf(admin, "/admin/users"),
            "email": "lead@lgd.test",
            "role": "lead",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 303

    lead = _client()
    _login(lead, "lead@lgd.test")
    # An admin chose the password, so the lead must replace it before anything else.
    assert lead.get("/batches").headers["location"] == "/account/password"
    changed = lead.post(
        "/account/password",
        data={"csrf_token": _csrf(lead, "/account/password"), "current": PASSWORD,
              "new": "lead's own long passphrase", "confirm": "lead's own long passphrase"},
    )  # fmt: skip
    assert changed.headers["location"] == "/dashboard?done=password_changed"
    batch_id = _upload_and_import(lead)

    page = lead.get(f"/batches/{batch_id}")
    assert page.status_code == 200
    assert "Shree Ganesh Jewellers Pvt Ltd" in page.text
    assert "priya.secret" not in page.text  # contact details stay in the vault

    with system_session() as db:
        batch = db.scalars(select(ImportBatch)).one()
        customers = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        candidates = db.scalars(select(DuplicateCandidate)).all()
        actions = set(db.scalars(select(AuditLog.action)).all())

    assert batch.status == "imported"
    assert batch.file_enc is None
    assert batch.rejected_rows == {
        "rows": [{"row": 5, "reason": "No company, contact name, email, phone or website"}]
    }
    assert [(c.source_row, c.status, c.kind) for c in customers] == [
        (2, "ready", "company"),
        (3, "ready", "company"),
        (4, "ready", "company"),
        (6, "needs_fix", "individual"),
    ]
    assert customers[1].business_domain == "shreeganesh.in"
    assert customers[2].business_domain is None  # free-mail only
    assert len(candidates) == 1
    assert set(candidates[0].reasons.split(",")) == {"domain", "name+city"}
    assert {"batch.uploaded", "batch.imported", "pii.viewed", "user.created"} <= actions

    # Merge the duplicate, keeping the record with contact details.
    keep = customers[0].id
    response = lead.post(
        f"/duplicates/{candidates[0].id}",
        data={
            "csrf_token": _csrf(lead, f"/batches/{batch_id}"),
            "action": "merge",
            "keep": str(keep),
        },
    )
    assert response.status_code == 303
    with system_session() as db:
        merged = db.get(Customer, customers[1].id)
        assert merged is not None
        assert (merged.status, merged.merged_into_id) == ("merged", keep)

    export = lead.get(f"/batches/{batch_id}/needs-fixing.csv")
    assert export.status_code == 200
    rows = list(csv.DictReader(io.StringIO(export.text.lstrip("﻿"))))
    issues = {(r["source_row"], r["issue"]) for r in rows}
    assert ("6", "NOT_RESEARCHABLE") in issues
    assert ("4", "FREE_MAIL_NO_WEBSITE") in issues

    # Mapping template saved for the next upload; the imported batch no longer offers mapping.
    with system_session() as db:
        template = db.scalars(select(MappingTemplate)).one()
    assert (template.tenant_id, template.name) == (seed.tenant_id, "CRM export")
    assert template.column_map["E-mail"] == "email"
    assert lead.get(f"/batches/{batch_id}/mapping").status_code == 303

    # No plaintext contact value in logs, in any non-vault table, or in exports.
    with get_engine().connect() as conn:
        dump = " ".join(
            str(row)
            for table in (
                "customers",
                "data_quality_issues",
                "audit_log",
                "import_batches",
                "duplicate_candidates",
                "mapping_templates",
            )
            for row in conn.execute(text(f"SELECT * FROM {table}"))
        )
        vault = " ".join(str(row) for row in conn.execute(text("SELECT * FROM customer_pii")))
    for value in SECRET_CONTACTS:
        assert value not in caplog.text, value
        assert value not in dump, value
        assert value not in vault, value
        assert value not in export.text, value


def test_rep_cannot_upload_and_csrf_is_required() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    add_user(seed, "rep@lgd.test", "rep")
    rep = _client()
    _login(rep, "rep@lgd.test")

    assert rep.get("/admin/users").status_code == 403
    page = rep.get("/batches")
    assert 'type="file"' not in page.text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    response = rep.post(
        "/batches",
        data={"csrf_token": csrf.group(1) if csrf else "x"},
        files={"file": ("c.csv", b"Company\nA\n", "text/csv")},
    )
    assert response.status_code == 403

    admin = _client()
    _login(admin, "admin@lgd.test")
    response = admin.post(
        "/batches",
        data={"csrf_token": "forged"},
        files={"file": ("c.csv", b"Company\nA\n", "text/csv")},
    )
    assert response.status_code == 403


def test_5000_row_upload_imports_within_a_minute() -> None:
    import time

    seed_tenant("LGD", "admin@lgd.test")
    lines = ["Company,E-mail,Phone,City,Country"]
    lines += [
        f"Jeweller {i} Ltd,owner{i}@jeweller{i}.example,+91 98{i:08d},City {i % 40},India"
        for i in range(5000)
    ]
    client = _client()
    _login(client, "admin@lgd.test")
    token = _csrf(client, "/batches")

    started = time.perf_counter()
    response = client.post(
        "/batches",
        data={"csrf_token": token},
        files={"file": ("big.csv", "\n".join(lines).encode(), "text/csv")},
    )
    mapping_url = response.headers["location"]
    response = client.post(
        mapping_url,
        data={"csrf_token": token, "col_0": "company_name", "col_1": "email",
              "col_2": "phone", "col_3": "city", "col_4": "country"},
    )  # fmt: skip
    elapsed = time.perf_counter() - started

    assert response.status_code == 303
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(Customer)) == 5000
    assert elapsed < 60, f"5,000-row import took {elapsed:.1f}s"


def test_other_tenant_cannot_open_batch() -> None:
    seed_tenant("LGD", "admin@lgd.test")
    seed_tenant("Other", "admin@other.test")
    owner = _client()
    _login(owner, "admin@lgd.test")
    batch_id = _upload_and_import(owner)

    intruder = _client()
    _login(intruder, "admin@other.test")

    assert intruder.get(f"/batches/{batch_id}").status_code == 404
    assert intruder.get(f"/batches/{batch_id}/needs-fixing.csv").status_code == 404
    assert "customers.csv" not in intruder.get("/batches").text


def test_accounting_export_imports_with_the_suggested_columns() -> None:
    from tests.test_intake_export_format import HEADERS, ROWS, xlsx_bytes

    seed_tenant("LGD", "admin@lgd.test")
    client = _client()
    _login(client, "admin@lgd.test")
    token = _csrf(client, "/batches")
    xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    uploaded = client.post(
        "/batches",
        data={"csrf_token": token},
        files={"file": ("Customer Data.xlsx", xlsx_bytes([HEADERS, *ROWS]), xlsx)},
    )
    mapping_url = uploaded.headers["location"]
    page = client.get(mapping_url).text
    selects = re.findall(r'<select name="(col_\d+)"(.*?)</select>', page, re.S)
    columns = [name for name, _ in selects]
    chosen = {
        name: found.group(1)
        for name, body in selects
        if (found := re.search(r'value="(\w+)" selected', body))
    }
    assert chosen[f"col_{HEADERS.index('Name')}"] == "company_name"
    assert chosen[f"col_{HEADERS.index('Contact Person')}"] == "contact_name"
    assert chosen[f"col_{HEADERS.index('ZIP')}"] == "address"

    form = {col: chosen.get(col, "") for col in columns} | {"csrf_token": token}
    assert client.post(mapping_url, data=form).status_code == 303
    with system_session() as db:
        rows = db.execute(
            select(
                Customer.external_ref, Customer.company_name, Customer.kind, Customer.status
            ).order_by(Customer.source_row)
        ).all()
    assert [tuple(r) for r in rows] == [
        ("BRIGHTST", "BRIGHTSTONE GEMS LLC", "company", "ready"),
        ("HARBRLUX", "1/HARBOUR LUXE", "company", "ready"),
        ("NORTHLGT", "NORTHLIGHT JEWELERS", "company", "ready"),
    ]
