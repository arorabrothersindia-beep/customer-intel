"""Who calls which customer (D82). Admins and leads assign customers to a person, in bulk or
one at a time; an unassigned customer is anyone's to call, and the first rep to log a call
on it becomes its owner. A rep's call queue holds their own customers and unassigned ones,
so two reps never ring the same jeweller."""

import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from app import audit
from app.models import Customer, User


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
    """A person's own customers and the unassigned ones: what their call queue holds."""
    return or_(Customer.owner_id.is_(None), Customer.owner_id == user_id)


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
