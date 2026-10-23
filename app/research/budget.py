"""Tenant monthly budget (FR-21): warn at 80%, hard stop at 100%.

Spend = LLM calls + provider calls this calendar month (UTC), from the cost ledgers.
A monthly budget of 0 means no limit is enforced.
"""

import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.llm.router import month_start
from app.models import LLMCall, ProviderCall, Tenant


def month_spent(db: Session, tenant_id: uuid.UUID) -> Decimal:
    since = month_start()
    total = Decimal(0)
    for model in (LLMCall, ProviderCall):
        value = db.scalar(
            select(func.coalesce(func.sum(model.cost_inr), 0)).where(
                model.tenant_id == tenant_id, model.created_at >= since
            )
        )
        total += Decimal(value or 0)
    return total


def month_left(db: Session, tenant: Tenant) -> Decimal | None:
    if tenant.monthly_budget_inr <= 0:
        return None
    return tenant.monthly_budget_inr - month_spent(db, tenant.id)


def check_month(db: Session, tenant: Tenant, warn_ratio: Decimal) -> bool:
    """True when the month's budget is used up. Raises the 80% warning once per month."""
    if tenant.monthly_budget_inr <= 0:
        return False
    spent = month_spent(db, tenant.id)
    this_month = month_start().date()
    if spent >= tenant.monthly_budget_inr * warn_ratio and tenant.budget_warned_for != this_month:
        tenant.budget_warned_for = this_month
        audit.record(
            db,
            tenant_id=tenant.id,
            user_id=None,
            action="budget.warning",
            target=str(tenant.id),
            details={"spent_inr": str(spent), "budget_inr": str(tenant.monthly_budget_inr)},
        )
    return spent >= tenant.monthly_budget_inr
