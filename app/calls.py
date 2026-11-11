"""Call outcomes (D70): what happened on a call decides when the customer is next due.

A rep logs one of six outcomes, an optional note and an optional follow-up date. The call queue
then hides the customer until they are due again: on the follow-up date when one was given,
otherwise after a rest that depends on the outcome. Follow-ups that have come due are shown
first. Days are the team's own (DISPLAY_TIMEZONE), not UTC.
"""

import datetime as dt
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app import audit
from app.fmt import local
from app.models import CallLog, Customer, User


@dataclass(frozen=True)
class Outcome:
    key: str
    label: str
    rest_days: int  # due again after this many days when no follow-up date is given
    needs_date: bool = False


OUTCOMES: dict[str, Outcome] = {
    o.key: o
    for o in (
        Outcome("reached", "Spoke with them", 14),
        Outcome("meeting", "Meeting booked", 30),
        Outcome("call_back", "Call back later", 0, needs_date=True),
        Outcome("voicemail", "Left a voicemail", 3),
        Outcome("no_answer", "No answer", 2),
        Outcome("not_interested", "Not interested", 180),
    )
}
NOTE_CHARS = 1000


class CallLogError(ValueError):
    pass


def today() -> dt.date:
    """The team's date, so a call at 23:30 in India counts as that day."""
    now = dt.datetime.now(dt.UTC)
    return (local(now) or now).date()


def follow_up_presets(day: dt.date) -> list[tuple[str, dt.date]]:
    """One-tap follow-up dates for the outcome form (D77): tomorrow, in 3 days, next Monday
    (a week on if today is Monday) and in 2 weeks."""
    monday = day + dt.timedelta(days=(7 - day.weekday()) % 7 or 7)
    return [
        ("Tomorrow", day + dt.timedelta(days=1)),
        ("In 3 days", day + dt.timedelta(days=3)),
        ("Next Monday", monday),
        ("In 2 weeks", day + dt.timedelta(days=14)),
    ]


def due_on(call: CallLog) -> dt.date:
    """When the customer is next due after this call."""
    if call.follow_up_on is not None:
        return call.follow_up_on
    called = local(call.created_at) or call.created_at
    return called.date() + dt.timedelta(days=OUTCOMES[call.outcome].rest_days)


def log_call(
    db: Session,
    *,
    customer: Customer,
    user_id: uuid.UUID,
    outcome: str,
    note: str,
    follow_up_on: dt.date | None,
    ip: str | None,
) -> CallLog:
    spec = OUTCOMES.get(outcome)
    if spec is None:
        raise CallLogError("Choose how the call went")
    if spec.needs_date and follow_up_on is None:
        raise CallLogError("Choose the day to call back")
    if follow_up_on is not None and follow_up_on < today():
        raise CallLogError("The follow-up date is in the past")
    call = CallLog(
        tenant_id=customer.tenant_id, customer_id=customer.id, user_id=user_id, outcome=outcome,
        note=note.strip()[:NOTE_CHARS] or None, follow_up_on=follow_up_on,
    )  # fmt: skip
    db.add(call)
    db.flush()
    # The note can hold personal details, so the audit trail records the outcome only.
    audit.record(
        db, tenant_id=customer.tenant_id, user_id=user_id, action="call.logged",
        target=str(customer.id), ip=ip, details={"outcome": outcome},
    )  # fmt: skip
    return call


def latest_calls(
    db: Session, customer_ids: Iterable[uuid.UUID] | None = None
) -> dict[uuid.UUID, CallLog]:
    """Each customer's most recent call (all customers when no ids are given). The database
    returns one row per customer, never every call ever logged (audit M5)."""
    query = (
        select(CallLog)
        .ext(distinct_on(CallLog.customer_id))
        .order_by(CallLog.customer_id, CallLog.created_at.desc())
    )
    if customer_ids is not None:
        ids = list(customer_ids)
        if not ids:
            return {}
        query = query.where(CallLog.customer_id.in_(ids))
    latest: dict[uuid.UUID, CallLog] = {}
    for call in db.scalars(query):
        latest.setdefault(call.customer_id, call)  # newest first within each customer
    return latest


def caller_names(db: Session, calls: Iterable[CallLog]) -> dict[uuid.UUID, str]:
    """Display names of the people who made these calls (email name when none is set)."""
    ids = {c.user_id for c in calls if c.user_id is not None}
    if not ids:
        return {}
    return {
        u.id: u.display_name or u.email.split("@")[0]
        for u in db.scalars(select(User).where(User.id.in_(ids)))
    }


def history(db: Session, customer_id: uuid.UUID, limit: int = 10) -> list[CallLog]:
    return list(
        db.scalars(
            select(CallLog)
            .where(CallLog.customer_id == customer_id)
            .order_by(CallLog.created_at.desc())
            .limit(limit)
        )
    )
