"""Upload -> mapping -> import pipeline for one batch (F1-F3, FR-2..FR-5)."""

import csv
import datetime as dt
import io
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import audit
from app.intake.dedupe import MatchKeys, find_duplicates, keys_for_record
from app.intake.mapping import apply_mapping
from app.intake.normalize import city_key
from app.intake.parse import Table, read_table
from app.intake.quality import clean_row, quality_score
from app.intake.records import CanonicalField, CleanRecord, MappedRow
from app.models import (
    CallLog,
    Customer,
    CustomerPii,
    DataQualityIssue,
    DuplicateCandidate,
    ImportBatch,
    SuppressionEntry,
)
from app.pii.crypto import PiiCipher, field_context
from app.pii.vault import build_pii_row, fill_pii_row

PREVIEW_ROWS = 10


@dataclass(frozen=True, slots=True)
class ImportSummary:
    imported: int
    rejected: int
    needs_fix: int
    duplicates: int
    suppressed: int = 0
    updated: int = 0  # rows whose customer ID was already on file: updated, not duplicated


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


def _customers_by_ref(db: Session, refs: set[str]) -> dict[str, list[Customer]]:
    """Customers on file per customer ID, oldest first. An ID the file repeats has several;
    the n-th row with that ID in a re-upload updates the n-th customer."""
    refs.discard("")
    if not refs:
        return {}
    found: dict[str, list[Customer]] = {}
    for customer in db.scalars(
        select(Customer)
        .where(Customer.external_ref.in_(refs), Customer.status != "merged")
        .order_by(Customer.created_at, Customer.source_row)
    ):
        if customer.external_ref:
            found.setdefault(customer.external_ref, []).append(customer)
    return found


def _apply_record(customer: Customer, record: CleanRecord, batch: ImportBatch) -> None:
    """Copy a cleaned row onto a new or re-imported customer. A changed website or domain sends
    the customer back through website resolution; research history is kept either way. A field
    a lead corrected by hand is never blanked by an empty cell (audit M11): a different value in
    the file still wins, the file being the record."""
    keep = {f for f in customer.edited_fields or [] if not getattr(record, f, None)}
    if "website" not in keep and (
        customer.business_domain != record.business_domain or customer.website_url != record.website
    ):
        customer.website_status = "unresolved"
        customer.resolved_website = None
        customer.website_confidence = None
        customer.website_source = None
        customer.website_signals = None
    customer.batch_id = batch.id
    customer.source_row = record.row_number
    customer.external_ref = record.external_ref
    customer.kind = record.kind
    if "company_name" not in keep:
        customer.company_name = record.company_name
        customer.company_key = record.company_key
        customer.legal_name = record.legal_name
        customer.trading_name = record.trading_name
    if "city" not in keep:
        customer.city = record.city
    customer.region = record.region
    if "country" not in keep:
        customer.country = record.country
    if "website" not in keep:
        customer.website_url = record.website
        customer.business_domain = record.business_domain
    customer.segment = record.segment
    customer.segment_kind = record.segment_kind
    customer.lead_status = record.lead_status
    customer.created_on = record.created_on
    customer.last_sale_on = record.last_sale_on
    customer.notes = record.notes
    customer.quality_score = quality_score(record)
    customer.status = "ready" if record.is_researchable else "needs_fix"


def _import_record(
    db: Session,
    cipher: PiiCipher,
    *,
    batch: ImportBatch,
    record: CleanRecord,
    existing: Customer | None,
    raw_row: dict[str, str] | None,
    source: str,
    opted_out: set[str],
) -> Customer:
    """One cleaned row onto a new or existing customer: business fields, the contact vault
    (with its blind indexes), data-quality issues and opt-outs. Shared by list imports and
    Ask Culet (D91), so both follow the same rules."""
    if existing is None:
        customer = Customer(id=uuid.uuid4(), tenant_id=batch.tenant_id)
        db.add(customer)
    else:
        customer = existing
    _apply_record(customer, record, batch)
    pii = db.get(CustomerPii, customer.id) if existing is not None else None
    if pii is None:
        db.add(
            build_pii_row(
                cipher,
                tenant_id=batch.tenant_id,
                customer_id=customer.id,
                record=record,
                source=source,
                raw_row=raw_row,
            )
        )
    else:
        fill_pii_row(cipher, pii, record=record, source=source, raw_row=raw_row)
    if existing is not None:
        for old_issue in db.scalars(
            select(DataQualityIssue).where(
                DataQualityIssue.customer_id == customer.id,
                DataQualityIssue.resolved.is_(False),
            )
        ):
            old_issue.resolved = True  # superseded by this import's findings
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
    return customer


def add_one(
    db: Session,
    cipher: PiiCipher,
    *,
    batch: ImportBatch,
    row: MappedRow,
    user_id: uuid.UUID,
    ip: str | None,
) -> Customer:
    """Add a single customer to an existing list, as if it were one more row of its file
    (D91: Ask Culet's "Chat lookups" list). Same cleaning, vault, issues, opt-outs and duplicate
    candidates as an upload; the caller looks for an existing customer first."""
    record = clean_row(row)
    opted_out = set(db.scalars(select(SuppressionEntry.value_hash)))
    customer = _import_record(
        db, cipher, batch=batch, record=record, existing=None, raw_row=None,
        source=f"chat:{batch.id}", opted_out=opted_out,
    )  # fmt: skip
    batch.row_count += 1
    db.flush()
    known = {
        frozenset((a, b))
        for a, b in db.execute(select(DuplicateCandidate.customer_a_id,
                                      DuplicateCandidate.customer_b_id))
    }  # fmt: skip
    keys = [keys_for_record(record, cipher, ref=str(customer.id))]
    others = [
        k
        for k in [*_existing_keys(db, batch.id), *_batch_keys(db, batch.id)]
        if k.ref != str(customer.id)
    ]
    for candidate in find_duplicates(keys, others):
        pair = (uuid.UUID(candidate.a), uuid.UUID(candidate.b))
        if frozenset(pair) not in known:
            db.add(
                DuplicateCandidate(
                    tenant_id=batch.tenant_id, batch_id=batch.id, customer_a_id=pair[0],
                    customer_b_id=pair[1], reasons=",".join(candidate.reasons),
                )
            )  # fmt: skip
    audit.record(
        db, tenant_id=batch.tenant_id, user_id=user_id, action="customer.added",
        target=str(customer.id), ip=ip, details={"batch": str(batch.id), "via": "chat"},
    )  # fmt: skip
    return customer


def _batch_keys(db: Session, batch_id: uuid.UUID) -> list[MatchKeys]:
    """Match keys of the customers already in this list (the chat list grows one at a time)."""
    rows = db.execute(
        select(Customer, CustomerPii)
        .outerjoin(CustomerPii, CustomerPii.customer_id == Customer.id)
        .where(Customer.batch_id == batch_id, Customer.status != "merged")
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

    raw_rows = {
        number: dict(zip(table.headers, cells, strict=True)) for number, cells in table.rows
    }
    on_file = _customers_by_ref(
        db, {row.values.get("external_ref", "").strip() for row in accepted}
    )
    new_keys: list[MatchKeys] = []
    needs_fix = 0
    suppressed = 0
    updated = 0
    seen_refs: dict[str, int] = {}  # rows so far per customer ID
    opted_out = set(db.scalars(select(SuppressionEntry.value_hash)))
    source = f"import:{batch.id}"
    for row in accepted:
        record = clean_row(row)
        ref = record.external_ref
        existing: Customer | None = None
        if ref:
            nth = seen_refs.get(ref, 0)
            seen_refs[ref] = nth + 1
            matches = on_file.get(ref, [])
            existing = matches[nth] if nth < len(matches) else None
        updated += existing is not None  # FR: re-upload by customer ID updates, never duplicates
        customer = _import_record(
            db, cipher, batch=batch, record=record, existing=existing,
            raw_row=raw_rows.get(record.row_number), source=source, opted_out=opted_out,
        )  # fmt: skip
        needs_fix += customer.status == "needs_fix"
        suppressed += bool(customer.suppressed)
        new_keys.append(keys_for_record(record, cipher, ref=str(customer.id)))

    db.flush()
    # A re-upload finds pairs it already recorded (and maybe a person already resolved): keep
    # the existing record rather than adding the same pair again.
    known = {
        frozenset((a, b))
        for a, b in db.execute(select(DuplicateCandidate.customer_a_id,
                                      DuplicateCandidate.customer_b_id))
    }  # fmt: skip
    candidates = [
        c
        for c in find_duplicates(new_keys, _existing_keys(db, batch.id))
        if frozenset((uuid.UUID(c.a), uuid.UUID(c.b))) not in known
    ]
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
        updated=updated,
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
            "updated": summary.updated,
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
        if keep_id is None or keep_id not in pair:
            raise DuplicateResolutionError("Choose which of the two customers to keep")
        (drop_id,) = pair - {keep_id}
        dropped = db.get(Customer, drop_id)
        if dropped is None or dropped.status == "merged":
            raise DuplicateResolutionError("Customer already merged")
        dropped.status = "merged"
        dropped.merged_into_id = keep_id
        _carry_over(db, dropped=dropped, keep_id=keep_id)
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


def _carry_over(db: Session, *, dropped: Customer, keep_id: uuid.UUID) -> None:
    """A merged duplicate is hidden everywhere (feat-9). Its research stops: the worker treats
    a merged customer like a suppressed one before every step, so a queued or running run is
    cancelled before it spends anything more (and the list still finishes as usual). What
    people did with it, its owner and its calls with booked follow-ups, moves to the kept one."""
    kept = db.get(Customer, keep_id)
    if kept is not None and kept.owner_id is None and dropped.owner_id is not None:
        kept.owner_id = dropped.owner_id
    db.execute(update(CallLog).where(CallLog.customer_id == dropped.id).values(customer_id=keep_id))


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
