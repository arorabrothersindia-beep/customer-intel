"""The Features page (D76): what the tool does, with this workspace's own numbers in the three
headline panels rather than sample figures. Company-level counts only; no spend, so every role
sees the same page."""

import datetime as dt
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Date, cast, exists, func, select
from sqlalchemy.orm import Session

from app import calls
from app.models import CallLog, Customer, Report, SocialAccount
from app.research.jewelry import TRADE_TOPICS
from app.web.customer_table import website_waiting

DAYS = 14  # the briefings chart

STRONG_FIT = 60  # a fit score at or above this is a strong prospect (Features, Customers)


@dataclass
class Features:
    customers: int
    ready: int
    briefings_week: int
    per_day: list[int]  # briefings written per UTC day, oldest first
    websites: int  # confirmed
    profiles: int  # accepted
    scored: int  # customers with a briefing and a fit score
    strong: int  # of those, fit STRONG_FIT or more
    trades: list[tuple[str, int]]  # the three commonest trade topics, as labels
    calls_week: int
    outcomes: list[tuple[str, int]]  # call outcome label and count this week, most first
    waiting: int  # websites and profiles waiting for a person

    @property
    def bars(self) -> list[int]:
        """Each day's height in percent of the busiest day; a day with none still shows."""
        top = max(self.per_day, default=0)
        return [max(6, round(100 * n / top)) if top else 6 for n in self.per_day]

    @property
    def strong_pct(self) -> int:
        return round(100 * self.strong / self.scored) if self.scored else 0

    def share(self, n: int, of: int) -> int:
        return round(100 * n / of) if of else 0


def load_features(db: Session, *, now: dt.datetime | None = None) -> Features:
    now = now or dt.datetime.now(dt.UTC)
    live = Customer.status != "merged"
    has_report = exists().where(Report.customer_id == Customer.id)

    def customers(*where: ColumnElement[bool]) -> int:
        return db.scalar(select(func.count()).select_from(Customer).where(live, *where)) or 0

    first_day = (now - dt.timedelta(days=DAYS - 1)).date()
    day = cast(func.timezone("UTC", Report.created_at), Date)
    written = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(day, func.count(func.distinct(Report.customer_id)))
            .where(day >= first_day)
            .group_by(day)
        ).all()
    )
    per_day = [written.get(first_day + dt.timedelta(days=i), 0) for i in range(DAYS)]

    scored = (live, has_report, Customer.priority_score.is_not(None))
    scores = db.scalars(select(Customer.priority_score).where(*scored)).all()
    topics: Counter[str] = Counter()
    for parts in db.scalars(select(Customer.priority_parts).where(live, has_report)):
        topics.update((parts or {}).get("trade", []))
    week = now - dt.timedelta(days=7)
    by_outcome = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(CallLog.outcome, func.count())
            .where(CallLog.created_at >= week)
            .group_by(CallLog.outcome)
        ).all()
    )
    profiles_waiting = (
        db.scalar(
            select(func.count())
            .select_from(SocialAccount)
            .join(Customer, Customer.id == SocialAccount.customer_id)
            .where(SocialAccount.status == "review", live)
        )
        or 0
    )
    return Features(
        customers=customers(),
        ready=customers(has_report),
        briefings_week=db.scalar(
            select(func.count(func.distinct(Report.customer_id))).where(Report.created_at >= week)
        )
        or 0,
        per_day=per_day,
        websites=customers(Customer.website_status == "confirmed"),
        profiles=db.scalar(
            select(func.count())
            .select_from(SocialAccount)
            .join(Customer, Customer.id == SocialAccount.customer_id)
            .where(SocialAccount.status == "accepted", live)
        )
        or 0,
        scored=len(scores),
        strong=sum(1 for s in scores if s is not None and s >= STRONG_FIT),
        trades=[(TRADE_TOPICS[k], n) for k, n in topics.most_common() if k in TRADE_TOPICS][:3],
        calls_week=sum(by_outcome.values()),
        outcomes=sorted(
            ((calls.OUTCOMES[k].label, n) for k, n in by_outcome.items() if k in calls.OUTCOMES),
            key=lambda pair: -pair[1],
        ),
        waiting=customers(website_waiting()) + profiles_waiting,
    )
