"""The dashboard (D68, redesigned for Luke's spec in D117, in colour in D120): one search to
research a company, the research figures that matter, who to call first, what the researched
companies are and sell, and the latest research activity.

Everything is read from the account's own data through the request's tenant session; nothing
is estimated or invented. Each figure and panel is one query and the activity list two.
"""

import datetime as dt
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.orm import Session

from app.models import Customer, Report, ResearchRun, ResearchSnapshot
from app.research.jewelry import TRADE_TOPICS
from app.web.history import user_names

ACTIVITY_LIMIT = 8
STRONG_FIT = 60  # a fit score at or above this is a strong prospect (Features, Customers)
PENDING = ("queued", "running")
ACTIVE = ("queued", "running", "review", "failed")  # runs worth listing before they finish
TOP_PROSPECTS = 5
BARS = 6  # rows in each of the two "your companies" panels
# One gemstone per thing, always in this order: neighbours stay apart for colour-blind readers.
GEMS = ("sapphire", "emerald", "amethyst", "ruby", "citrine", "aqua")
# How they trade, not what they sell: shown by type of business instead.
NOT_PRODUCTS = {TRADE_TOPICS[k] for k in ("wholesale", "retail", "b2b_terms")}
# Fit bands, strongest first: (label, lowest score).
FIT_BANDS = (("80 and over", 80), ("60 to 79", 60), ("40 to 59", 40), ("Under 40", 0))


def gem_of(name: str) -> str:
    """A company's own gemstone, the same on every visit."""
    return GEMS[sum(name.casefold().encode()) % len(GEMS)]


@dataclass
class Activity:
    customer_id: uuid.UUID
    company: str
    status: str  # a run status: queued, running, review, failed, done, partial
    at: dt.datetime
    who: str  # who asked, for a finished pass; "" otherwise
    has_report: bool

    @property
    def gem(self) -> str:
        return gem_of(self.company)


@dataclass
class Prospect:
    customer_id: uuid.UUID
    company: str
    place: str
    score: int

    @property
    def gem(self) -> str:
        return gem_of(self.company)


@dataclass
class Slice:
    """One row of a bar list or one arc of the fit ring."""

    label: str
    count: int
    pct: float  # of the longest bar, or of the ring
    start: float = 0  # where the arc begins, percent round the ring
    gem: str = ""


@dataclass
class Dashboard:
    researched: int  # companies with any research
    succeeded: int  # companies with a briefing
    pending: int  # latest research queued or running
    failed: int  # latest research failed
    activity: list[Activity] = field(default_factory=list[Activity])
    prospects: list[Prospect] = field(default_factory=list[Prospect])
    fit: list[Slice] = field(default_factory=list[Slice])
    scored: int = 0  # companies with a briefing and a fit score
    strong: int = 0  # of those, at STRONG_FIT or above
    kinds: list[Slice] = field(default_factory=list[Slice])
    products: list[Slice] = field(default_factory=list[Slice])


def _latest_status() -> ColumnElement[str]:
    return (
        select(ResearchRun.status)
        .where(ResearchRun.customer_id == Customer.id)
        .order_by(ResearchRun.created_at.desc())
        .limit(1)
        .correlate(Customer)
        .scalar_subquery()
    )


def _count(db: Session, tenant_id: uuid.UUID, *where: ColumnElement[bool]) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Customer)
            .where(Customer.tenant_id == tenant_id, Customer.status != "merged", *where)
        )
        or 0
    )


def load_dashboard(db: Session, tenant_id: uuid.UUID) -> Dashboard:
    latest = _latest_status()
    scores = _scores(db, tenant_id)
    kinds, products = _what_they_are(db, tenant_id)
    return Dashboard(
        prospects=top_prospects(db, tenant_id),
        fit=fit_bands(scores),
        scored=len(scores),
        strong=sum(1 for s in scores if s >= STRONG_FIT),
        kinds=kinds,
        products=products,
        researched=_count(db, tenant_id, exists().where(ResearchRun.customer_id == Customer.id)),
        succeeded=_count(db, tenant_id, exists().where(Report.customer_id == Customer.id)),
        pending=_count(db, tenant_id, latest.in_(PENDING)),
        failed=_count(db, tenant_id, latest == "failed"),
        activity=recent_research(db, tenant_id, limit=ACTIVITY_LIMIT),
    )


def _briefed(tenant_id: uuid.UUID) -> tuple[ColumnElement[bool], ...]:
    return (
        Customer.tenant_id == tenant_id,
        Customer.status != "merged",
        Customer.priority_score.is_not(None),
        exists().where(Report.customer_id == Customer.id),
    )


def _scores(db: Session, tenant_id: uuid.UUID) -> list[int]:
    rows = db.scalars(select(Customer.priority_score).where(*_briefed(tenant_id)))
    return [int(s) for s in rows if s is not None]


def top_prospects(db: Session, tenant_id: uuid.UUID) -> list[Prospect]:
    """The strongest fits with a briefing to read, never one who opted out."""
    rows = db.execute(
        select(
            Customer.id,
            Customer.company_name,
            Customer.city,
            Customer.region,
            Customer.country,
            Customer.priority_score,
        )
        .where(*_briefed(tenant_id), Customer.suppressed.is_(False))
        .order_by(Customer.priority_score.desc(), Customer.company_name)
        .limit(TOP_PROSPECTS)
    ).all()
    return [
        Prospect(
            cid,
            name or "(no company name)",
            ", ".join(p for p in ((city or "").title(), region) if p) or country or "",
            int(score),
        )
        for cid, name, city, region, country, score in rows
        if score is not None
    ]  # fmt: skip


def fit_bands(scores: list[int]) -> list[Slice]:
    """How the fit scores spread, as arcs of a ring."""
    out: list[Slice] = []
    top, start = 101, 0.0
    for label, low in FIT_BANDS:
        n = sum(1 for s in scores if low <= s < top)
        pct = 100 * n / len(scores) if scores else 0.0
        out.append(Slice(label, n, pct, start))
        top, start = low, start + pct
    return out


def _texts(value: Any) -> list[str]:
    return [str(v) for v in cast(list[Any], value)] if isinstance(value, list) else []


def _bars(counts: Counter[str]) -> list[Slice]:
    top = counts.most_common(BARS)
    return [
        Slice(label, n, 100 * n / top[0][1], gem=GEMS[i % len(GEMS)])
        for i, (label, n) in enumerate(top)
    ]


def _what_they_are(db: Session, tenant_id: uuid.UUID) -> tuple[list[Slice], list[Slice]]:
    """Types of business and products, from each company's newest research. A company can be
    several types and sell several things, so the bars do not add up to the total."""
    rows = db.execute(
        select(ResearchSnapshot.data["business_types"], ResearchSnapshot.data["categories"])
        .join(Customer, Customer.id == ResearchSnapshot.customer_id)
        .where(
            ResearchSnapshot.tenant_id == tenant_id,
            Customer.tenant_id == tenant_id,
            Customer.status != "merged",
        )
        .distinct(ResearchSnapshot.customer_id)
        .order_by(ResearchSnapshot.customer_id, ResearchSnapshot.created_at.desc())
    ).all()
    kinds: Counter[str] = Counter()
    products: Counter[str] = Counter()
    for types, cats in rows:
        kinds.update(_texts(types))
        products.update(c for c in _texts(cats) if c not in NOT_PRODUCTS)
    return _bars(kinds), _bars(products)


def recent_research(db: Session, tenant_id: uuid.UUID, *, limit: int) -> list[Activity]:
    """The latest research: runs still on their way (or stopped) and finished passes, newest
    first. Two queries, merged here."""
    names = user_names(db, tenant_id)
    reported = exists().where(Report.customer_id == Customer.id)
    live = (Customer.tenant_id == tenant_id, Customer.status != "merged")
    when = func.coalesce(ResearchRun.finished_at, ResearchRun.started_at, ResearchRun.created_at)
    runs = db.execute(
        select(Customer.id, Customer.company_name, ResearchRun.status, when, reported)
        .join(Customer, Customer.id == ResearchRun.customer_id)
        .where(ResearchRun.tenant_id == tenant_id, ResearchRun.status.in_(ACTIVE), *live)
        .order_by(when.desc())
        .limit(limit)
    ).all()
    passes = db.execute(
        select(
            Customer.id,
            Customer.company_name,
            ResearchSnapshot.status,
            ResearchSnapshot.created_at,
            reported,
            ResearchSnapshot.requested_by,
        )
        .join(Customer, Customer.id == ResearchSnapshot.customer_id)
        .where(ResearchSnapshot.tenant_id == tenant_id, *live)
        .order_by(ResearchSnapshot.created_at.desc())
        .limit(limit)
    ).all()
    out = [
        Activity(cid, name or "(no company name)", str(status), at, "", bool(ready))
        for cid, name, status, at, ready in runs
    ]
    for cid, name, status, at, ready, who in passes:
        out.append(
            Activity(
                cid,
                name or "(no company name)",
                status,
                at,
                names.get(who, "Someone") if who else "Automatic",
                bool(ready),
            )
        )
    out.sort(key=lambda a: a.at, reverse=True)
    return out[:limit]
