"""Who calls which customer (D82). Admins and leads assign customers to a person, in bulk or
one at a time; an unassigned customer is anyone's to call, and the first rep to log a call
on it becomes its owner. A rep's call queue holds their own customers and unassigned ones,
so two reps never ring the same jeweller."""

import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from app import audit
from app.models import AuditLog, CallLog, Customer, User


def people(db: Session) -> list[tuple[uuid.UUID, str]]:
    """Active users a customer can be given to, by name."""
    rows = db.execute(
        select(User.id, User.display_name, User.email).where(User.active.is_(True))
    ).all()
    return sorted(((i, name or email) for i, name, email in rows), key=lambda p: p[1].lower())


def names(db: Session, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = db.execute(select(User.id, User.display_name, User.email).where(User.id.in_(wanted)))
    return {i: name or email for i, name, email in rows.all()}


def mine_or_free(user_id: uuid.UUID) -> ColumnElement[bool]:
    """A person's own customers and the unassigned ones: what their call queue holds. A
    customer of someone who was deactivated is unassigned in all but name (feat-4)."""
    return or_(
        Customer.owner_id.is_(None),
        Customer.owner_id == user_id,
        Customer.owner_id.in_(select(User.id).where(User.active.is_(False))),
    )


def owner_filter(value: str, me: uuid.UUID | None) -> ColumnElement[bool] | None:
    """The table's Owner filter: "me", "none", a person's id, or anything else for anyone."""
    if value == "me" and me is not None:
        return Customer.owner_id == me
    if value == "none":
        return Customer.owner_id.is_(None)
    try:
        return Customer.owner_id == uuid.UUID(value)
    except ValueError:
        return None


def assign(
    db: Session,
    customers: Sequence[Customer],
    owner_id: uuid.UUID | None,
    *,
    by: uuid.UUID,
    ip: str | None,
) -> int:
    """Give customers to a person (None: unassign). Returns how many changed."""
    if owner_id is not None:
        owner = db.get(User, owner_id)
        if owner is None or not owner.active:
            raise ValueError("That person can't be given customers")
    changed = [c for c in customers if c.owner_id != owner_id]
    for customer in changed:
        customer.owner_id = owner_id
        audit.record(
            db, tenant_id=customer.tenant_id, user_id=by, action="customer.assigned",
            target=str(customer.id), ip=ip, details={"owner": str(owner_id) if owner_id else None},
        )  # fmt: skip
    return len(changed)


def claim(db: Session, customer: Customer, user_id: uuid.UUID, ip: str | None) -> bool:
    """The first rep to call an unassigned customer becomes its owner."""
    if customer.owner_id is not None:
        return False
    customer.owner_id = user_id
    audit.record(
        db, tenant_id=customer.tenant_id, user_id=user_id, action="customer.claimed",
        target=str(customer.id), ip=ip,
    )  # fmt: skip
    return True


def unclaim_after_undo(db: Session, customer: Customer, user_id: uuid.UUID, ip: str | None) -> bool:
    """Undo of the call that claimed a customer gives the customer back (feat-5): only when
    that person owns it because they claimed it (not because a lead assigned it since) and has
    no other call on it left. Call after the call row is deleted and flushed."""
    if customer.owner_id != user_id:
        return False
    other_calls = db.scalar(
        select(CallLog.id)
        .where(CallLog.customer_id == customer.id, CallLog.user_id == user_id)
        .limit(1)
    )
    if other_calls is not None:
        return False
    last = db.scalar(
        select(AuditLog)
        .where(
            AuditLog.target == str(customer.id),
            AuditLog.action.in_(("customer.claimed", "customer.assigned")),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    if last is None or last.action != "customer.claimed" or last.user_id != user_id:
        return False
    customer.owner_id = None
    audit.record(
        db, tenant_id=customer.tenant_id, user_id=user_id, action="customer.assigned",
        target=str(customer.id), ip=ip, details={"owner": None, "reason": "call_undone"},
    )  # fmt: skip
    return True
