"""The only code path that writes or reads decrypted contact fields."""

import json
import uuid
from dataclasses import dataclass
from typing import cast

import phonenumbers
from sqlalchemy.orm import Session

from app import audit
from app.intake.quality import postcode_of
from app.intake.records import CleanRecord
from app.models import CustomerPii
from app.pii.crypto import PiiCipher, field_context

_FIELDS = ("contact_name", "phone", "email", "address")


@dataclass(frozen=True, slots=True)
class Contact:
    contact_name: str | None
    phone: str | None
    email: str | None
    address: str | None


def _encrypt(
    cipher: PiiCipher, tenant_id: uuid.UUID, customer_id: uuid.UUID, field: str, value: str | None
) -> bytes | None:
    if value is None:
        return None
    return cipher.encrypt(value, context=field_context(str(tenant_id), str(customer_id), field))


def build_pii_row(
    cipher: PiiCipher,
    *,
    tenant_id: uuid.UUID,
    customer_id: uuid.UUID,
    record: CleanRecord,
    source: str,
    raw_row: dict[str, str] | None = None,
) -> CustomerPii:
    row = CustomerPii(tenant_id=tenant_id, customer_id=customer_id, source=source)
    fill_pii_row(cipher, row, record=record, source=source, raw_row=raw_row)
    return row


def fill_pii_row(
    cipher: PiiCipher,
    row: CustomerPii,
    *,
    record: CleanRecord,
    source: str,
    raw_row: dict[str, str] | None = None,
) -> None:
    """Set every vault field from a cleaned record; a re-import overwrites the old values.

    `raw_row` is the original row (header -> cell), kept so the export can return the file's
    own columns unchanged.
    """
    values = {
        "contact_name": record.contact_name,
        "phone": record.phone_e164,
        "email": record.email,
        "address": record.address,
        "emails": "; ".join(record.emails) or None,
        "raw_row": json.dumps(raw_row, ensure_ascii=False) if raw_row else None,
    }
    for field, value in values.items():
        setattr(row, f"{field}_enc", _encrypt(cipher, row.tenant_id, row.customer_id, field, value))
    row.email_bidx = cipher.blind_index("email", record.email) if record.email else None
    row.phone_bidx = cipher.blind_index("phone", record.phone_e164) if record.phone_e164 else None
    row.source = source


@dataclass(frozen=True, slots=True)
class MatchHints:
    """Contact details used only to recognise the customer's own website on this server.

    Never sent to search engines, crawlers or language models, and never stored in signals:
    only whether each one was found on the page is kept."""

    phone_digits: str | None  # national number, e.g. "2122214400"
    postcode: str | None


def matching_hints(
    db: Session, cipher: PiiCipher, *, customer_id: uuid.UUID, country: str | None
) -> MatchHints:
    """Phone and postcode for website matching. Audited like any other vault read."""
    row = db.get(CustomerPii, customer_id)
    if row is None:
        return MatchHints(None, None)
    phone = _decrypt(cipher, row, "phone")
    address = _decrypt(cipher, row, "address")
    audit.record(
        db,
        tenant_id=row.tenant_id,
        user_id=None,
        action="pii.used_for_matching",
        target=str(customer_id),
        details={"purpose": "website verification", "fields": ["phone", "address"]},
    )
    digits = None
    if phone:
        try:
            digits = str(phonenumbers.parse(phone).national_number)
        except phonenumbers.NumberParseException:
            digits = None
    return MatchHints(digits, postcode_of(address, country))


def read_address(cipher: PiiCipher, row: CustomerPii) -> str | None:
    """The stored address, for matching on this server (Ask Culet, D91). The caller audits the
    lookup once; addresses are compared here and never shown or sent anywhere."""
    return _decrypt(cipher, row, "address")


def _decrypt(cipher: PiiCipher, row: CustomerPii, field: str) -> str | None:
    token: bytes | None = getattr(row, f"{field}_enc")
    if token is None:
        return None
    return cipher.decrypt(
        token, context=field_context(str(row.tenant_id), str(row.customer_id), field)
    )


def read_raw_row(cipher: PiiCipher, row: CustomerPii) -> dict[str, str]:
    """The original file row, for export only (not audited per row: the export is audited)."""
    if row.raw_row_enc is None:
        return {}
    context = field_context(str(row.tenant_id), str(row.customer_id), "raw_row")
    data = cast(object, json.loads(cipher.decrypt(row.raw_row_enc, context=context)))
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in cast(dict[object, object], data).items()}


def read_contact(
    db: Session,
    cipher: PiiCipher,
    *,
    customer_id: uuid.UUID,
    viewer_id: uuid.UUID,
    ip: str | None,
    purpose: str,
) -> Contact | None:
    """Decrypt a customer's contact fields for display. Every call is audited."""
    row = db.get(CustomerPii, customer_id)
    if row is None:
        return None
    decrypted: dict[str, str | None] = {}
    for field in _FIELDS:
        token: bytes | None = getattr(row, f"{field}_enc")
        context = field_context(str(row.tenant_id), str(customer_id), field)
        decrypted[field] = cipher.decrypt(token, context=context) if token else None
    audit.record(
        db,
        tenant_id=row.tenant_id,
        user_id=viewer_id,
        action="pii.viewed",
        target=str(customer_id),
        ip=ip,
        details={"purpose": purpose},
    )
    return Contact(**decrypted)
