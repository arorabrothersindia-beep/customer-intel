"""Tenant monthly budget (FR-21): warn at 80%, hard stop at 100%.

Spend = LLM calls + provider calls this calendar month (UTC), from the cost ledgers.
A monthly budget of 0 means no limit is enforced.
"""

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.llm.router import month_start
from app.models import LLMBatchItem, LLMCall, ProviderCall, ResearchRun, Tenant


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
    return total + reserved(db, tenant_id, since)


# A batched request is billed when its answer arrives but charged when a run reads it: until
# then its estimate counts as spent, so queueing a long list cannot run past a limit (audit H4).
PENDING = ("new", "submitting", "submitted", "succeeded")


def reserved(db: Session, tenant_id: uuid.UUID, since: dt.datetime) -> Decimal:
    value = db.scalar(
        select(func.coalesce(func.sum(LLMBatchItem.estimate_inr), 0)).where(
            LLMBatchItem.tenant_id == tenant_id,
            LLMBatchItem.created_at >= since,
            LLMBatchItem.charged.is_(False),
            LLMBatchItem.status.in_(PENDING),
        )
    )
    return Decimal(value or 0)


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


@dataclass(frozen=True, slots=True)
class Estimate:
    customers: int
    expected_inr: Decimal | None  # None until some customers have been researched
    worst_inr: Decimal  # every customer hitting the per-customer cap
    per_customer_inr: Decimal | None
    based_on: int  # finished runs the average comes from


def estimate(db: Session, *, customers: int, per_customer_cap: Decimal) -> Estimate:
    """Expected cost of researching `customers`, from this workspace's recent runs."""
    recent = (
        select(ResearchRun.cost_inr)
        .where(ResearchRun.status.in_(("done", "partial", "review")), ResearchRun.cost_inr > 0)
        .order_by(ResearchRun.finished_at.desc().nulls_last())
        .limit(100)
        .subquery()
    )
    n, avg = db.execute(select(func.count(), func.avg(recent.c.cost_inr))).one()
    per = Decimal(avg).quantize(Decimal("0.01")) if n else None
    return Estimate(
        customers=customers,
        expected_inr=(per * customers).quantize(Decimal("1")) if per is not None else None,
        worst_inr=(per_customer_cap * customers).quantize(Decimal("1")),
        per_customer_inr=per,
        based_on=n,
    )
