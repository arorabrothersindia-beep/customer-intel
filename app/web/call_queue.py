"""The call queue: every customer with a briefing, best fit first (the home page).

A rep's question is "who do I call next, and why"; the priority score and its reasons answer
it. Facts are counted per customer from their latest run (one grouped query), and the side
panel for leads shows what is waiting on them and how the newest list is doing.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlencode

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app import calls
from app.models import CallLog, Claim, Customer, ImportBatch, Report, ResearchRun
from app.reports.erp_facts import ERP_FIELD
from app.research.queue import TERMINAL
from app.web.customer_table import review_filter

PAGE_SIZE = 50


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
    resting: int = 0  # called recently and not due yet (hidden unless show_all)
    show_all: bool = False

    @property
    def first(self) -> int:
        return (self.page - 1) * PAGE_SIZE + 1 if self.rows else 0

    @property
    def last(self) -> int:
        return (self.page - 1) * PAGE_SIZE + len(self.rows)


def load_queue(
    db: Session, *, list_id: uuid.UUID | None, page: int, for_staff: bool, show_all: bool = False
) -> CallQueue:
    has_report = exists().where(Report.customer_id == Customer.id)
    scope = [Customer.status != "merged", has_report]
    if list_id is not None:
        scope.append(Customer.batch_id == list_id)
    # D70: a customer called recently waits until due again; follow-ups that are due lead.
    today = calls.today()
    called = calls.latest_calls(db)
    due = {
        cid for cid, c in called.items() if c.follow_up_on is not None and c.follow_up_on <= today
    }
    resting = {cid for cid, c in called.items() if calls.due_on(c) > today}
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
            "list": list_id or "",
            "page": page,
            "all": 1 if show_all else "",
        } | changes
        query = urlencode({k: v for k, v in params.items() if v not in ("", None, 1)})
        return "/queue" + (f"?{query}" if query else "")

    result = CallQueue(
        rows=[QueueRow(c, 0, names.get(c.batch_id, "List"), called.get(c.id)) for c in customers],
        total=total, page=page, pages=pages, list_id=list_id,
        lists=[(bid, name) for bid, name in names.items() if bid in with_reports], link=link,
    )  # fmt: skip
    _count_facts(db, result.rows)
    result.show_all = show_all
    result.resting = len(resting - due)
    if due:
        follow = db.scalars(
            select(Customer).where(
                Customer.id.in_(due), Customer.status != "merged",
                *([Customer.batch_id == list_id] if list_id is not None else []),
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
    counts: dict[str, int] = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(ResearchRun.status, func.count())
            .where(ResearchRun.batch_id == batch.id)
            .group_by(ResearchRun.status)
        ).all()
    )
    spent = db.scalar(
        select(func.coalesce(func.sum(ResearchRun.cost_inr), 0)).where(
            ResearchRun.batch_id == batch.id
        )
    )
    ready = counts.get("done", 0) + counts.get("partial", 0)
    review = counts.get("review", 0)
    finished = sum(n for status, n in counts.items() if status in TERMINAL)
    return ListProgress(
        batch=batch, total=sum(counts.values()), ready=ready, review=review,
        other=finished - ready - review, running=sum(counts.values()) - finished,
        spent=Decimal(spent or 0),
    )  # fmt: skip
