"""Insight cards on the Dashboard (D78): signals the tool already knows but no page puts in
front of anyone, each one sentence and one action. They sit beside "what waits for you"
(the review queue, failures and fixes) and never repeat it. A person can dismiss a card; it
comes back only when its number changes."""

import calendar
import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.fmt import inr
from app.models import CallLog, Customer, DuplicateCandidate, Feedback, Report, Tenant
from app.research.budget import month_spent
from app.web.dashboard import STRONG_FIT

MAX_CARDS = 3


@dataclass(frozen=True)
class Insight:
    key: str  # what it is and its number, so dismissing hides only this reading
    title: str
    text: str
    action: str
    href: str


def load_insights(
    db: Session, tenant_id: uuid.UUID, role: str, *, now: dt.datetime | None = None
) -> list[Insight]:
    now = now or dt.datetime.now(dt.UTC)
    live = Customer.status != "merged"
    out: list[Insight] = []

    uncalled = (
        db.scalar(
            select(func.count())
            .select_from(Customer)
            .where(
                live,
                Customer.priority_score >= STRONG_FIT,
                Customer.suppressed.is_(False),  # opted out: never suggested for a call
                exists().where(Report.customer_id == Customer.id),
                ~exists().where(CallLog.customer_id == Customer.id),
            )
        )
        or 0
    )
    if uncalled:
        out.append(Insight(
            f"uncalled-{uncalled}", "Strong fits waiting",
            f"{uncalled} customer{'s' if uncalled != 1 else ''} with fit {STRONG_FIT} or more "
            f"{'have' if uncalled != 1 else 'has'} a briefing but no call yet.",
            "Open call queue", f"/queue?fit={STRONG_FIT}",
        ))  # fmt: skip

    pairs = db.execute(
        select(DuplicateCandidate.batch_id, func.count())
        .where(DuplicateCandidate.status == "open")
        .group_by(DuplicateCandidate.batch_id)
        .order_by(func.count().desc())
    ).all()
    if pairs:
        total = sum(n for _, n in pairs)
        out.append(Insight(
            f"duplicates-{total}", "Possible duplicates",
            f"{total} pair{'s' if total != 1 else ''} of rows look like the same company; "
            "merging them saves researching one twice.",
            "Review duplicates", f"/batches/{pairs[0][0]}#duplicates",
        ))  # fmt: skip

    if role == "admin":
        tenant = db.get(Tenant, tenant_id)
        budget = tenant.monthly_budget_inr if tenant else Decimal(0)
        spent = month_spent(db, tenant_id)
        days = calendar.monthrange(now.year, now.month)[1]
        if budget > 0 and spent > 0 and now.day >= 3:  # too early in the month to project
            projected = spent / now.day * days
            if projected > budget:
                out.append(Insight(
                    f"pace-{now:%Y-%m}", "Budget pace",
                    f"At this month's pace research would spend {inr(projected, 0)} of your "
                    f"{inr(budget, 0)} budget, and pauses at the limit.",
                    "Adjust budget", "/admin/settings#budget",
                ))  # fmt: skip
        flagged = (
            db.scalar(
                select(func.count())
                .select_from(Feedback)
                .where(
                    Feedback.verdict.in_(("wrong", "outdated", "wrong_profile")),
                    Feedback.created_at >= now - dt.timedelta(days=7),
                )
            )
            or 0
        )
        if flagged:
            out.append(Insight(
                f"flags-{flagged}", "Reps flagged research",
                f"{flagged} fact{'s or profiles' if flagged != 1 else ' or profile'} marked wrong "
                "or out of date this week.",
                "See rep feedback", "/admin/feedback",
            ))  # fmt: skip
    return out[:MAX_CARDS]
