"""Whose companies a person reviews (D131): a sales admin reviews every company; a sales rep
reviews the websites and social pages of the companies they searched for themselves, on the
dashboard or in Ask Culet. A search is in the audit log, with who made it, either way."""

import uuid

from sqlalchemy import ColumnElement, String, cast, select, true
from sqlalchemy.orm import Session

from app.auth.service import AuthContext
from app.models import AuditLog, Customer

SEARCHED = ("company.lookup", "customer.added")


def searched_by(user_id: uuid.UUID) -> ColumnElement[bool]:
    """Customers this person looked up or added."""
    asked = select(AuditLog.target).where(
        AuditLog.user_id == user_id, AuditLog.action.in_(SEARCHED), AuditLog.target.is_not(None)
    )
    return cast(Customer.id, String).in_(asked)


def mine(ctx: AuthContext) -> ColumnElement[bool]:
    """What this person may review: everything for a sales admin."""
    return true() if ctx.role == "admin" else searched_by(ctx.user_id)


def may_review(db: Session, ctx: AuthContext, customer_id: uuid.UUID) -> bool:
    if ctx.role == "admin":
        return True
    found = db.scalar(select(Customer.id).where(Customer.id == customer_id, mine(ctx)).limit(1))
    return found is not None
