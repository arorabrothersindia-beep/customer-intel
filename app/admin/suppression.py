"""Suppression list (FR-24): opted-out people and businesses are never researched again."""

import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app import audit
from app.intake.normalize import company_key, normalize_email, normalize_phone, normalize_website
from app.models import Customer, CustomerPii, ImportBatch, ResearchRun, SuppressionEntry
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


def _matching(db: Session, cipher: PiiCipher, kind: Kind, value_hash: str) -> list[Customer]:
    """Customers not yet suppressed that this entry would catch."""
    return [
        customer
        for customer in db.scalars(select(Customer).where(Customer.suppressed.is_(False)))
        if (kind, value_hash) in keys_for(db, cipher, customer)
    ]


@dataclass
class Preview:
    customers: int
    lists: list[str]
    queued: int  # research runs that would be cancelled
    already_listed: bool


def preview(
    db: Session, cipher: PiiCipher, *, kind: Kind, value: str, country: str | None = None
) -> Preview:
    """What adding this opt-out would do, before anything changes."""
    value_hash = cipher.blind_index(kind, normalized(kind, value, country))
    hit = _matching(db, cipher, kind, value_hash)
    ids = [c.id for c in hit]
    lists = sorted(
        set(
            db.scalars(
                select(ImportBatch.file_name).where(ImportBatch.id.in_({c.batch_id for c in hit}))
            )
        )
    )
    queued = len(
        db.scalars(
            select(ResearchRun.id).where(
                ResearchRun.customer_id.in_(ids), ResearchRun.status == "queued"
            )
        ).all()
    ) if ids else 0  # fmt: skip
    listed = db.scalar(
        select(SuppressionEntry.id).where(
            SuppressionEntry.kind == kind, SuppressionEntry.value_hash == value_hash
        )
    )
    return Preview(len(hit), lists, queued, listed is not None)


def remove(
    db: Session,
    cipher: PiiCipher,
    *,
    entry: SuppressionEntry,
    reason: str,
    user_id: uuid.UUID,
    ip: str | None,
) -> int:
    """Take an opt-out off the list. Customers it alone kept out can be researched again;
    returns how many. The reason is kept in the audit log."""
    if not reason.strip():
        raise SuppressionError("Say why the opt-out is being removed")
    kind = entry.kind
    db.execute(delete(SuppressionEntry).where(SuppressionEntry.id == entry.id))
    db.flush()
    released = 0
    for customer in db.scalars(select(Customer).where(Customer.suppressed.is_(True))):
        if not is_suppressed(db, cipher, customer):
            customer.suppressed = False
            released += 1
    audit.record(
        db,
        tenant_id=entry.tenant_id,
        user_id=user_id,
        action="suppression.removed",
        target=str(entry.id),
        ip=ip,
        details={"kind": kind, "reason": reason.strip()[:200], "customers_released": released},
    )
    return released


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
    log_entry: bool = True,
) -> int:
    """Add one entry (if new) and suppress every matching customer. Returns customers hit.
    Also written to the erasure log, so a restore cannot undo the opt-out (audit M6)."""
    if log_entry:
        from app.admin import erasure_log

        erasure_log.record(tenant_id=tenant_id, suppress=[(kind, value_hash)])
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
    for customer in _matching(db, cipher, kind, value_hash):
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
