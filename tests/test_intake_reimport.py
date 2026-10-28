"""Re-uploading the ERP export updates customers by A/c ID instead of duplicating them."""

import pytest
from sqlalchemy import select

from app.db.session import tenant_session
from app.intake.mapping import suggest_mapping
from app.intake.service import ImportSummary, create_batch, import_batch
from app.models import AuditLog, Customer, CustomerPii, DataQualityIssue, DuplicateCandidate
from app.pii.crypto import PiiCipher
from app.pii.vault import MatchHints, matching_hints, read_raw_row
from tests.factories import Seed, seed_tenant
from tests.test_intake_export_format import HEADERS, ROWS, xlsx_bytes

pytestmark = pytest.mark.usefixtures("db_clean")


def _import(cipher: PiiCipher, seed: Seed, rows: list[list[object]]) -> ImportSummary:
    with tenant_session(seed.tenant_id) as db:
        batch, table = create_batch(
            db,
            cipher,
            tenant_id=seed.tenant_id,
            user_id=seed.admin_id,
            file_name="Customer_Details.xlsx",
            data=xlsx_bytes([HEADERS, *rows]),
            max_rows=100,
            ip=None,
        )
        db.flush()
        summary = import_batch(
            db,
            cipher,
            batch=batch,
            mapping=suggest_mapping(table.headers),
            user_id=seed.admin_id,
            max_rows=100,
            ip=None,
        )
        db.commit()
        return summary


def test_reupload_updates_by_account_id(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    assert _import(cipher, seed, ROWS).updated == 0
    changed = [list(row) for row in ROWS]
    changed[0][15] = "Etailers."  # segment changed in the ERP
    assert _import(cipher, seed, changed).updated == 3

    with tenant_session(seed.tenant_id) as db:
        customers = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        assert [c.external_ref for c in customers] == ["BRIGHTST", "HARBRLUX", "NORTHLGT"]
        assert customers[0].segment == "Etailers"
        assert customers[0].segment_kind == "etailer"
        assert customers[1].trading_name == "HARBOUR LUXE"
        assert len({c.batch_id for c in customers}) == 1  # all moved to the latest upload
        assert db.scalars(select(DuplicateCandidate)).all() == []
        open_issues = db.scalars(
            select(DataQualityIssue).where(DataQualityIssue.resolved.is_(False))
        ).all()
        assert len({(i.customer_id, i.code) for i in open_issues}) == len(open_issues)
        pii = db.get(CustomerPii, customers[0].id)
        assert pii is not None
        raw = read_raw_row(cipher, pii)
        assert raw["A/c ID"] == "BRIGHTST"
        assert raw["Segment"] == "Etailers."  # the file's own spelling, for the export
        assert set(raw) == set(HEADERS)


def test_same_account_id_twice_in_one_file_is_flagged(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    twin = list(ROWS[2])
    twin[1] = "SOMETHING ELSE ENTIRELY"
    _import(cipher, seed, [*ROWS, twin])

    with tenant_session(seed.tenant_id) as db:
        assert len(db.scalars(select(Customer)).all()) == 4
        reasons = [c.reasons for c in db.scalars(select(DuplicateCandidate))]
        assert reasons == ["account id,email,phone"]  # the copied row shares all three

    # Re-uploading the same file updates both rows with that ID; no third copy appears.
    assert _import(cipher, seed, [*ROWS, twin]).updated == 4
    with tenant_session(seed.tenant_id) as db:
        assert len(db.scalars(select(Customer)).all()) == 4


def test_match_hints_come_from_the_vault_and_are_audited(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    _import(cipher, seed, ROWS)

    with tenant_session(seed.tenant_id) as db:
        first = db.scalars(select(Customer).where(Customer.external_ref == "BRIGHTST")).one()
        assert first.region == "NY"
        hints = matching_hints(db, cipher, customer_id=first.id, country=first.country)
        db.commit()
        assert hints == MatchHints(phone_digits="2122214400", postcode="10036")
        audited = db.scalars(
            select(AuditLog).where(AuditLog.action == "pii.used_for_matching")
        ).all()
        assert [a.target for a in audited] == [str(first.id)]
        assert "2122214400" not in str(audited[0].details)
