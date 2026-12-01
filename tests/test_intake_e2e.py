"""Intake end to end: signed-out pages go to sign-in, and an import keeps every contact value
in the vault (statuses, duplicates and rejected rows as the rules say)."""

import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.config import get_settings
from app.db.session import get_engine, system_session, tenant_session
from app.intake.mapping import suggest_mapping
from app.intake.service import create_batch, import_batch, load_table
from app.main import create_app
from app.models import AuditLog, Customer, DuplicateCandidate, ImportBatch
from app.pii.crypto import PiiCipher
from tests.factories import seed_tenant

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


def test_unauthenticated_pages_redirect_to_login() -> None:
    response = TestClient(create_app(), follow_redirects=False).get("/customers")

    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fcustomers"


def test_an_import_keeps_contact_details_in_the_vault(
    cipher: PiiCipher, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    seed = seed_tenant("LGD", "admin@lgd.test")
    rows = get_settings().max_upload_rows
    with tenant_session(seed.tenant_id) as db:
        batch, _ = create_batch(
            db, cipher, tenant_id=seed.tenant_id, user_id=seed.admin_id,
            file_name="customers.csv", data=UPLOAD.encode(), max_rows=rows, ip=None,
        )  # fmt: skip
        db.flush()
        headers = load_table(cipher, batch, max_rows=rows).headers
        import_batch(db, cipher, batch=batch, mapping=suggest_mapping(headers),
                     user_id=seed.admin_id, max_rows=rows, ip=None)  # fmt: skip
        db.commit()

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
    assert {"batch.uploaded", "batch.imported"} <= actions

    # No plaintext contact value in logs or in any non-vault table.
    with get_engine().connect() as conn:
        dump = " ".join(
            str(row)
            for table in (
                "customers",
                "data_quality_issues",
                "audit_log",
                "import_batches",
                "duplicate_candidates",
            )
            for row in conn.execute(text(f"SELECT * FROM {table}"))
        )
        vault = " ".join(str(row) for row in conn.execute(text("SELECT * FROM customer_pii")))
    for value in SECRET_CONTACTS:
        assert value not in caplog.text, value
        assert value not in dump, value
        assert value not in vault, value
