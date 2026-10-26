"""Upload -> mapping -> import pipeline for one batch (F1-F3, FR-2..FR-5)."""

import csv
import datetime as dt
import io
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.intake.dedupe import MatchKeys, find_duplicates, keys_for_record
from app.intake.mapping import apply_mapping
from app.intake.normalize import city_key
from app.intake.parse import Table, read_table
from app.intake.quality import clean_row, quality_score
from app.intake.records import CanonicalField, CleanRecord
from app.models import (
    Customer,
    CustomerPii,
    DataQualityIssue,
    DuplicateCandidate,
    ImportBatch,
    SuppressionEntry,
)
from app.pii.crypto import PiiCipher, field_context
from app.pii.vault import build_pii_row

PREVIEW_ROWS = 10


@dataclass(frozen=True, slots=True)
class ImportSummary:
    imported: int
    rejected: int
    needs_fix: int
    duplicates: int
    suppressed: int = 0


def _file_context(batch: ImportBatch) -> bytes:
    return field_context(str(batch.tenant_id), str(batch.id), "upload")


def create_batch(
    db: Session,
    cipher: PiiCipher,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    file_name: str,
    data: bytes,
    max_rows: int,
    ip: str | None,
) -> tuple[ImportBatch, Table]:
    """Validate the file and keep it encrypted until the mapping is confirmed."""
    table = read_table(file_name, data, max_rows=max_rows)
    batch = ImportBatch(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        uploaded_by=user_id,
        file_name=file_name[-255:],
        row_count=len(table.rows),
    )
    batch.file_enc = cipher.encrypt_bytes(data, context=_file_context(batch))
    db.add(batch)
    audit.record(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="batch.uploaded",
        target=str(batch.id),
        ip=ip,
        details={"rows": batch.row_count},
    )
    return batch, table


def load_table(cipher: PiiCipher, batch: ImportBatch, *, max_rows: int) -> Table:
    if batch.file_enc is None:
        raise ValueError("Batch file is no longer stored")
    data = cipher.decrypt_bytes(batch.file_enc, context=_file_context(batch))
    return read_table(batch.file_name, data, max_rows=max_rows)


def _existing_keys(db: Session, batch_id: uuid.UUID) -> list[MatchKeys]:
    rows = db.execute(
        select(Customer, CustomerPii)
        .outerjoin(CustomerPii, CustomerPii.customer_id == Customer.id)
        .where(Customer.batch_id != batch_id, Customer.status != "merged")
    ).all()
    return [
        MatchKeys(
            ref=str(customer.id),
            is_existing=True,
            email_bidx=pii.email_bidx if pii else None,
            phone_bidx=pii.phone_bidx if pii else None,
            domain=customer.business_domain,
            company_key=customer.company_key,
            city_key=city_key(customer.city),
            country=customer.country,
        )
        for customer, pii in rows
    ]


def _suppression_hashes(cipher: PiiCipher, record: CleanRecord) -> set[str]:
    hashes: set[str] = set()
    if record.email:
        hashes.add(cipher.blind_index("email", record.email))
    if record.phone_e164:
        hashes.add(cipher.blind_index("phone", record.phone_e164))
    if record.business_domain:
        hashes.add(cipher.blind_index("domain", record.business_domain))
    if record.company_key:
        hashes.add(cipher.blind_index("company", record.company_key))
    return hashes


def import_batch(
    db: Session,
    cipher: PiiCipher,
    *,
    batch: ImportBatch,
    mapping: dict[str, CanonicalField | None],
    user_id: uuid.UUID,
    max_rows: int,
    ip: str | None,
) -> ImportSummary:
    table = load_table(cipher, batch, max_rows=max_rows)
    accepted, rejected = apply_mapping(table, mapping)

    new_keys: list[MatchKeys] = []
    needs_fix = 0
    suppressed = 0
    opted_out = set(db.scalars(select(SuppressionEntry.value_hash)))
    for row in accepted:
        record = clean_row(row)
        customer = Customer(
            id=uuid.uuid4(),
            tenant_id=batch.tenant_id,
            batch_id=batch.id,
            source_row=record.row_number,
            external_ref=record.external_ref,
            kind=record.kind,
            company_name=record.company_name,
            company_key=record.company_key,
            city=record.city,
            country=record.country,
            website_url=record.website,
            business_domain=record.business_domain,
            quality_score=quality_score(record),
            status="ready" if record.is_researchable else "needs_fix",
            notes=record.notes,
        )
        needs_fix += customer.status == "needs_fix"
        db.add(customer)
        db.add(
            build_pii_row(
                cipher,
                tenant_id=batch.tenant_id,
                customer_id=customer.id,
                record=record,
                source=f"import:{batch.id}",
            )
        )
        db.add_all(
            DataQualityIssue(
                tenant_id=batch.tenant_id,
                customer_id=customer.id,
                code=issue.code,
                field=issue.field,
                severity=issue.severity,
                suggestion=issue.suggestion,
            )
            for issue in record.issues
        )
        if opted_out and _suppression_hashes(cipher, record) & opted_out:
            customer.suppressed = True  # FR-24: opted out earlier; never researched
            suppressed += 1
        new_keys.append(keys_for_record(record, cipher, ref=str(customer.id)))

    db.flush()
    candidates = find_duplicates(new_keys, _existing_keys(db, batch.id))
    db.add_all(
        DuplicateCandidate(
            tenant_id=batch.tenant_id,
            batch_id=batch.id,
            customer_a_id=uuid.UUID(candidate.a),
            customer_b_id=uuid.UUID(candidate.b),
            reasons=",".join(candidate.reasons),
        )
        for candidate in candidates
    )

    batch.status = "imported"
    batch.column_map = {header: target for header, target in mapping.items()}
    batch.rejected_rows = {"rows": [{"row": r.row_number, "reason": r.reason} for r in rejected]}
    batch.file_enc = None  # the raw file is not kept after import
    summary = ImportSummary(
        imported=len(accepted),
        rejected=len(rejected),
        needs_fix=needs_fix,
        duplicates=len(candidates),
        suppressed=suppressed,
    )
    audit.record(
        db,
        tenant_id=batch.tenant_id,
        user_id=user_id,
        action="batch.imported",
        target=str(batch.id),
        ip=ip,
        details={
            "imported": summary.imported,
            "rejected": summary.rejected,
            "needs_fix": summary.needs_fix,
            "duplicates": summary.duplicates,
            "suppressed": summary.suppressed,
        },
    )
    return summary


class DuplicateResolutionError(ValueError):
    pass


def resolve_duplicate(
    db: Session,
    *,
    candidate_id: uuid.UUID,
    action: Literal["merge", "dismiss"],
    keep_id: uuid.UUID | None,
    user_id: uuid.UUID,
    ip: str | None,
) -> DuplicateCandidate:
    """Merge marks the other customer as merged into `keep_id`; no row is deleted."""
    candidate = db.get(DuplicateCandidate, candidate_id)
    if candidate is None:
        raise DuplicateResolutionError("Duplicate candidate not found")
    if candidate.status != "open":
        raise DuplicateResolutionError("Duplicate candidate already resolved")
    pair = {candidate.customer_a_id, candidate.customer_b_id}
    if action == "merge":
        if keep_id not in pair:
            raise DuplicateResolutionError("Choose which of the two customers to keep")
        (drop_id,) = pair - {keep_id}
        dropped = db.get(Customer, drop_id)
        if dropped is None or dropped.status == "merged":
            raise DuplicateResolutionError("Customer already merged")
        dropped.status = "merged"
        dropped.merged_into_id = keep_id
    candidate.status = "merged" if action == "merge" else "dismissed"
    candidate.resolved_by = user_id
    candidate.resolved_at = dt.datetime.now(dt.UTC)
    audit.record(
        db,
        tenant_id=candidate.tenant_id,
        user_id=user_id,
        action=f"duplicate.{candidate.status}",
        target=str(candidate.id),
        ip=ip,
        details={"keep": str(keep_id) if keep_id else None},
    )
    return candidate


def needs_fixing_csv(db: Session, batch_id: uuid.UUID) -> str:
    """One line per open issue: customer reference, company, issue and suggested fix."""
    rows = db.execute(
        select(Customer, DataQualityIssue)
        .join(DataQualityIssue, DataQualityIssue.customer_id == Customer.id)
        .where(
            Customer.batch_id == batch_id,
            DataQualityIssue.resolved.is_(False),
            DataQualityIssue.severity != "info",
        )
        .order_by(Customer.source_row, DataQualityIssue.code)
    ).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["source_row", "external_ref", "company_name", "quality_score", "issue", "field", "fix"]
    )
    for customer, issue in rows:
        writer.writerow(
            [
                customer.source_row,
                _csv_safe(customer.external_ref),
                _csv_safe(customer.company_name),
                customer.quality_score,
                issue.code,
                issue.field or "",
                issue.suggestion,
            ]
        )
    return buffer.getvalue()


def _csv_safe(value: str | None) -> str:
    """Neutralize spreadsheet formula injection in exported cells."""
    if not value:
        return ""
    return "'" + value if value[0] in "=+-@\t\r" else value
