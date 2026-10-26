"""Suppression list (FR-24): opted-out people and businesses are never researched again."""

import uuid
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import audit
from app.intake.normalize import company_key, normalize_email, normalize_phone, normalize_website
from app.models import Customer, CustomerPii, ResearchRun, SuppressionEntry
from app.pii.crypto import PiiCipher

Kind = Literal["email", "phone", "domain", "company"]


class SuppressionError(ValueError):
    pass


def normalized(kind: Kind, value: str, country: str | None = None) -> str:
    """Same normalization as intake, so a suppression matches imported records."""
    if kind == "email":
        email, _, issue = normalize_email(value)
        if email is None or issue:
            raise SuppressionError("Not a valid email address")
        return email
    if kind == "phone":
        phone, issue = normalize_phone(value, country)
        if phone is None or issue:
            raise SuppressionError("Not a valid phone number; include the + country code")
        return phone
    if kind == "domain":
        text = value.strip().lower()
        host = normalize_website(text)[1] or (text.split("@")[-1] if "@" in text else None)
        if not host:
            raise SuppressionError("Not a valid domain")
        return host
    key = company_key(value)
    if not key:
        raise SuppressionError("Enter a company name")
    return key


def keys_for(db: Session, cipher: PiiCipher, customer: Customer) -> list[tuple[Kind, str]]:
    """The blind indexes a customer would match on."""
    keys: list[tuple[Kind, str]] = []
    pii = db.get(CustomerPii, customer.id)
    if pii is not None and pii.email_bidx:
        keys.append(("email", pii.email_bidx))
    if pii is not None and pii.phone_bidx:
        keys.append(("phone", pii.phone_bidx))
    if customer.business_domain:
        keys.append(("domain", cipher.blind_index("domain", customer.business_domain)))
    if customer.company_key:
        keys.append(("company", cipher.blind_index("company", customer.company_key)))
    return keys


def is_suppressed(db: Session, cipher: PiiCipher, customer: Customer) -> bool:
    keys = keys_for(db, cipher, customer)
    if not keys:
        return False
    hashes = [h for _, h in keys]
    return (
        db.scalar(
            select(SuppressionEntry.id).where(SuppressionEntry.value_hash.in_(hashes)).limit(1)
        )
        is not None
    )


def add(
    db: Session,
    cipher: PiiCipher,
    *,
    tenant_id: uuid.UUID,
    kind: Kind,
    value_hash: str,
    reason: str,
    user_id: uuid.UUID | None,
    ip: str | None,
) -> int:
    """Add one entry (if new) and suppress every matching customer. Returns customers hit."""
    exists = db.scalar(
        select(SuppressionEntry.id).where(
            SuppressionEntry.kind == kind, SuppressionEntry.value_hash == value_hash
        )
    )
    if exists is None:
        db.add(
            SuppressionEntry(
                tenant_id=tenant_id,
                kind=kind,
                value_hash=value_hash,
                reason=reason[:200],
                created_by=user_id,
            )
        )
    hit = 0
    for customer in db.scalars(select(Customer).where(Customer.suppressed.is_(False))):
        if any(h == value_hash and k == kind for k, h in keys_for(db, cipher, customer)):
            customer.suppressed = True
            hit += 1
            db.execute(
                update(ResearchRun)
                .where(ResearchRun.customer_id == customer.id, ResearchRun.status == "queued")
                .values(status="cancelled")
            )
    audit.record(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="suppression.added",
        ip=ip,
        details={"kind": kind, "customers_suppressed": hit},
    )
    return hit


def add_value(
    db: Session,
    cipher: PiiCipher,
    *,
    tenant_id: uuid.UUID,
    kind: Kind,
    value: str,
    reason: str,
    user_id: uuid.UUID,
    ip: str | None,
    country: str | None = None,
) -> int:
    value_hash = cipher.blind_index(kind, normalized(kind, value, country))
    return add(
        db,
        cipher,
        tenant_id=tenant_id,
        kind=kind,
        value_hash=value_hash,
        reason=reason,
        user_id=user_id,
        ip=ip,
    )
