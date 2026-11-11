"""Fix a customer's details in the app instead of re-uploading the spreadsheet.

The edited fields go through the same cleaning and scoring as an import, so quality score,
data issues and "ready to research" stay consistent with what an upload would produce.
Contact details stay in the vault; they are decrypted (and the view audited) only so the
score and issues account for them.
"""

import uuid

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app import audit
from app.intake.quality import clean_row, quality_score
from app.intake.records import MappedRow
from app.models import Customer, DataQualityIssue
from app.pii.crypto import PiiCipher
from app.pii.vault import read_contact

EDITABLE = ("company_name", "website", "city", "country")


def repair_customer(
    db: Session,
    cipher: PiiCipher,
    *,
    customer: Customer,
    values: dict[str, str],
    user_id: uuid.UUID,
    ip: str | None,
) -> list[str]:
    """Apply edited fields; returns the names of fields that changed."""
    contact = read_contact(
        db, cipher, customer_id=customer.id, viewer_id=user_id, ip=ip, purpose="data_repair"
    )
    before = {
        "company_name": customer.company_name or "",
        "website": customer.website_url or "",
        "city": customer.city or "",
        "country": customer.country or "",
    }
    raw: dict[str, str] = {k: (values.get(k) or "").strip() for k in EDITABLE}
    if contact is not None:
        raw |= {
            "contact_name": contact.contact_name or "",
            "phone": contact.phone or "",
            "email": contact.email or "",
            "address": contact.address or "",
        }
    if customer.external_ref:
        raw["external_ref"] = customer.external_ref
    record = clean_row(MappedRow(row_number=customer.source_row, values=raw))  # pyright: ignore[reportArgumentType]

    changed = [k for k in EDITABLE if (raw[k] or "") != before[k]]
    if changed:  # remembered, so a re-import with a blank cell does not undo it (audit M11)
        edited: set[str] = {*(customer.edited_fields or []), *changed}
        customer.edited_fields = sorted(edited)
    if "website" in changed:
        # A new address must be resolved again; the old verdict no longer applies.
        customer.website_status = "unresolved"
        customer.resolved_website = None
        customer.website_confidence = None
        customer.website_source = None
        customer.website_signals = None
    customer.kind = record.kind
    customer.company_name = record.company_name
    customer.company_key = record.company_key
    # Research searches by the trading name and the queue shows it first (feat-8): a corrected
    # company name must reach them, as an import does (_apply_record).
    customer.legal_name = record.legal_name
    customer.trading_name = record.trading_name
    customer.city = record.city
    customer.region = record.region
    customer.country = record.country
    customer.website_url = record.website
    customer.business_domain = record.business_domain
    customer.quality_score = quality_score(record)
    if customer.status != "merged":
        customer.status = "ready" if record.is_researchable else "needs_fix"

    db.execute(
        delete(DataQualityIssue).where(
            DataQualityIssue.customer_id == customer.id, DataQualityIssue.resolved.is_(False)
        )
    )
    db.add_all(
        DataQualityIssue(
            tenant_id=customer.tenant_id,
            customer_id=customer.id,
            code=issue.code,
            field=issue.field,
            severity=issue.severity,
            suggestion=issue.suggestion,
        )
        for issue in record.issues
    )
    audit.record(
        db,
        tenant_id=customer.tenant_id,
        user_id=user_id,
        action="customer.edited",
        target=str(customer.id),
        ip=ip,
        details={"fields": changed},  # names only, never the values
    )
    return changed
