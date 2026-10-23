"""The only code path that writes or reads decrypted contact fields."""

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app import audit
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
) -> CustomerPii:
    values = {
        "contact_name": record.contact_name,
        "phone": record.phone_e164,
        "email": record.email,
        "address": record.address,
    }
    encrypted = {
        f"{field}_enc": _encrypt(cipher, tenant_id, customer_id, field, value)
        for field, value in values.items()
    }
    return CustomerPii(
        tenant_id=tenant_id,
        customer_id=customer_id,
        **encrypted,
        email_bidx=cipher.blind_index("email", record.email) if record.email else None,
        phone_bidx=cipher.blind_index("phone", record.phone_e164) if record.phone_e164 else None,
        source=source,
    )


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
