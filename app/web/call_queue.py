"""The call queue: every customer with a briefing, best fit first (the home page).

A rep's question is "who do I call next, and why"; the priority score and its reasons answer
it. Facts are counted per customer from their latest run (one grouped query), and the side
panel for leads shows what is waiting on them and how the newest list is doing.
"""

import datetime as dt
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlencode

from sqlalchemy import ColumnElement, and_, exists, false, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import InstrumentedAttribute, Session

from app import calls
from app.localtime import open_pairs
from app.models import CallLog, Claim, Customer, ImportBatch, Report, ResearchRun
from app.reports.erp_facts import ERP_FIELD
from app.research.queue import TERMINAL, customer_run_counts, list_spend
from app.web.customer_table import review_filter
from app.web.owners import mine_or_free

PAGE_SIZE = 50


FIT_STEPS = (50, 70, 80)  # the minimum-fit choices offered


@dataclass(frozen=True)
class QueueFilters:
    """Narrow the queue; every field lives in the URL so a lead can send a rep the exact list."""

    segment: str = ""
    min_fit: int = 0
    state: str = ""  # a US state or Canadian province code
    fresh: bool = False  # not called yet
    now: bool = False  # inside their business hours right now

    @property
    def active(self) -> bool:
        return bool(self.segment or self.min_fit or self.state or self.fresh or self.now)


@dataclass
class QueueRow:
    customer: Customer
    facts: int
    list_name: str
    last_call: CallLog | None = None


@dataclass
class ListProgress:
    batch: ImportBatch
    total: int
    ready: int
    review: int
    other: int  # failed, cancelled or no briefing
    running: int
    spent: Decimal


@dataclass
class CallQueue:
    rows: Sequence[QueueRow]
    total: int
    page: int
    pages: int
    list_id: uuid.UUID | None
    lists: list[tuple[uuid.UUID, str]]
    link: Callable[..., str]
    waiting: list[Customer] = field(default_factory=list[Customer])
    waiting_total: int = 0
    latest: ListProgress | None = None
    follow_ups: list[QueueRow] = field(default_factory=list[QueueRow])  # due today or earlier
    whose: str = ""  # "mine" (own and unassigned) or "all" (D82)
    resting: int = 0  # called recently and not due yet (hidden unless show_all)
    show_all: bool = False
    filters: QueueFilters = field(default_factory=QueueFilters)
    segments: list[str] = field(default_factory=list[str])
    states: list[str] = field(default_factory=list[str])

    @property
    def first(self) -> int:
        return (self.page - 1) * PAGE_SIZE + 1 if self.rows else 0

    @property
    def last(self) -> int:
        return (self.page - 1) * PAGE_SIZE + len(self.rows)


def _matches(
    db: Session, f: QueueFilters, base: list[ColumnElement[bool]], called: set[uuid.UUID]
) -> list[ColumnElement[bool]]:
    """SQL conditions for the chosen filters (D72)."""
    conds: list[ColumnElement[bool]] = []
    if f.segment:
        conds.append(Customer.segment == f.segment)
    if f.min_fit:
        conds.append(Customer.priority_score >= f.min_fit)
    if f.state:
        conds.append(func.upper(Customer.region) == f.state.upper())
    if f.fresh and called:
        conds.append(Customer.id.notin_(called))
    if f.now:
        pairs = db.execute(select(Customer.country, Customer.region).where(*base).distinct()).all()
        open_now = open_pairs((country, region) for country, region in pairs)

        def same(
            column: InstrumentedAttribute[str | None], value: str | None
        ) -> ColumnElement[bool]:
            return column.is_(None) if value is None else column == value

        conds.append(
            or_(*(and_(same(Customer.country, c), same(Customer.region, r)) for c, r in open_now))
            if open_now
            else false()
        )
    return conds


def load_queue(
    db: Session,
    *,
    list_id: uuid.UUID | None,
    page: int,
    for_staff: bool,
    show_all: bool = False,
    filters: QueueFilters | None = None,
    owner: uuid.UUID | None = None,
) -> CallQueue:
    f = filters or QueueFilters()
    has_report = exists().where(Report.customer_id == Customer.id)
    # FR-24: an opted-out customer is never in the queue or its follow-ups.
    base = [Customer.status != "merged", Customer.suppressed.is_(False), has_report]
    scope = list(base)
    if list_id is not None:
        scope.append(Customer.batch_id == list_id)
    # D70: a customer called recently waits until due again; follow-ups that are due lead.
    today = calls.today()
    called = calls.latest_calls(db)
    narrowing = _matches(db, f, scope, set(called))
    if owner is not None:  # D82: this person's customers and the unassigned ones
        narrowing.append(mine_or_free(owner))
    scope += narrowing
    due = {
        cid for cid, c in called.items() if c.follow_up_on is not None and c.follow_up_on <= today
    }
    resting = {cid for cid, c in called.items() if calls.due_on(c) > today}
    in_view = list(scope)  # this list, these filters, this person: before the resting cut
    out_of_list: set[uuid.UUID] = due if show_all else due | resting
    if out_of_list:
        scope.append(Customer.id.notin_(out_of_list))
    total = db.scalar(select(func.count()).select_from(Customer).where(*scope)) or 0
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(page, 1), pages)
    customers = db.scalars(
        select(Customer)
        .where(*scope)
        .order_by(
            Customer.priority_score.desc().nulls_last(),
            func.lower(Customer.company_name),
            Customer.source_row,
        )
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    ).all()
    names: dict[uuid.UUID, str] = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(ImportBatch.id, ImportBatch.file_name).order_by(ImportBatch.created_at.desc())
        ).all()
    )
    with_reports = set(
        db.scalars(
            select(Customer.batch_id).where(has_report, Customer.status != "merged").distinct()
        )
    )

    def link(**changes: object) -> str:
        params: dict[str, object] = {
            "list": list_id or "", "page": page, "all": 1 if show_all else "",
            "segment": f.segment, "fit": f.min_fit or "", "state": f.state,
            "fresh": 1 if f.fresh else "", "now": 1 if f.now else "", "whose": result.whose,
        } | changes  # fmt: skip
        defaults = {"page": 1}
        query = urlencode(
            {k: v for k, v in params.items() if v not in ("", None, False) and defaults.get(k) != v}
        )
        return "/queue" + (f"?{query}" if query else "")

    result = CallQueue(
        rows=[QueueRow(c, 0, names.get(c.batch_id, "List"), called.get(c.id)) for c in customers],
        total=total, page=page, pages=pages, list_id=list_id,
        lists=[(bid, name) for bid, name in names.items() if bid in with_reports], link=link,
    )  # fmt: skip
    _count_facts(db, result.rows)
    result.show_all = show_all
    result.filters = f
    result.segments = sorted(
        s for s in db.scalars(select(Customer.segment).where(*base).distinct()) if s
    )
    result.states = sorted(
        {r.upper() for r in db.scalars(select(Customer.region).where(*base).distinct()) if r}
    )
    # Only the ones "Show them" would bring back (feat-7), not every rested customer anywhere.
    hidden = resting - due
    result.resting = (
        db.scalar(
            select(func.count()).select_from(Customer).where(*in_view, Customer.id.in_(hidden))
        )
        or 0
        if hidden
        else 0
    )
    if due:
        follow = db.scalars(
            select(Customer).where(
                Customer.id.in_(due), Customer.status != "merged", Customer.suppressed.is_(False),
                *([Customer.batch_id == list_id] if list_id is not None else []), *narrowing,
            )
        ).all()  # fmt: skip
        rows = [QueueRow(c, 0, names.get(c.batch_id, "List"), called[c.id]) for c in follow]
        rows.sort(
            key=lambda r: (
                called[r.customer.id].follow_up_on or today,
                -(r.customer.priority_score or 0),
            )
        )
        _count_facts(db, rows)
        result.follow_ups = rows
    if for_staff:
        result.waiting = list(
            db.scalars(
                select(Customer)
                .where(Customer.status != "merged", review_filter())
                .order_by(Customer.website_confidence.desc().nulls_last(), Customer.company_name)
                .limit(3)
            )
        )
        result.waiting_total = (
            db.scalar(
                select(func.count())
                .select_from(Customer)
                .where(Customer.status != "merged", review_filter())
            )
            or 0
        )
        result.latest = latest_list_progress(db)
    return result


def due_follow_ups(db: Session, *, owner: uuid.UUID | None = None) -> list[dt.date]:
    """The follow-up date of each customer whose latest call booked one that is due now: the
    same customers as the queue's follow-ups (not merged; with `owner`, that person's and the
    unassigned ones, as their queue holds). The bell and the Dashboard count these (feat-6).
    One latest call per customer from the database, not every call ever logged."""
    latest = (
        select(CallLog.customer_id, CallLog.follow_up_on)
        .ext(distinct_on(CallLog.customer_id))
        .order_by(CallLog.customer_id, CallLog.created_at.desc())
        .subquery()
    )
    query = (
        select(latest.c.follow_up_on)
        .join(Customer, Customer.id == latest.c.customer_id)
        .where(
            latest.c.follow_up_on.is_not(None),
            latest.c.follow_up_on <= calls.today(),
            Customer.status != "merged",
            Customer.suppressed.is_(False),  # FR-24: opted out, never called
        )
    )
    if owner is not None:
        query = query.where(mine_or_free(owner))
    return [day for day in db.scalars(query) if day is not None]


def _count_facts(db: Session, rows: Sequence[QueueRow]) -> None:
    """Verified web facts (not the record's own) from each customer's latest run."""
    if not rows:
        return
    ids = [r.customer.id for r in rows]
    latest: dict[uuid.UUID, uuid.UUID] = {}
    for run_id, customer_id in db.execute(
        select(ResearchRun.id, ResearchRun.customer_id)
        .where(ResearchRun.customer_id.in_(ids))
        .order_by(ResearchRun.created_at)
    ).all():
        latest[customer_id] = run_id
    counts: dict[uuid.UUID, int] = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(Claim.run_id, func.count())
            .where(
                Claim.run_id.in_(list(latest.values())),
                Claim.status == "verified",
                Claim.field != ERP_FIELD,
            )
            .group_by(Claim.run_id)
        ).all()
    )
    for row in rows:
        run_id = latest.get(row.customer.id)
        row.facts = counts.get(run_id, 0) if run_id else 0


def latest_list_progress(db: Session) -> ListProgress | None:
    """How the newest imported list stands: briefings ready, waiting for review, the rest."""
    batch = db.scalar(
        select(ImportBatch)
        .where(ImportBatch.status == "imported")
        .order_by(ImportBatch.created_at.desc())
        .limit(1)
    )
    if batch is None:
        return None
    counts: dict[str, int] = dict(customer_run_counts(db, batch.id).get(batch.id, {}))
    spent = list_spend(db, batch.id)  # follows the customers after a re-upload (audit H5)
    ready = counts.get("done", 0) + counts.get("partial", 0)
    review = counts.get("review", 0)
    finished = sum(n for status, n in counts.items() if status in TERMINAL)
    return ListProgress(
        batch=batch, total=sum(counts.values()), ready=ready, review=review,
        other=finished - ready - review, running=sum(counts.values()) - finished,
        spent=Decimal(spent or 0),
    )  # fmt: skip
