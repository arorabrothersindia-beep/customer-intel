"""The customer table shared by a list page and the all-customers page.

Search, status filters, data-issue filter, sort and pagination all run in the database, so
a 5,000-row list behaves like a 5-row one. Per-row extras (latest run, profiles, report
version) are loaded for the visible page only.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from urllib.parse import urlencode

from sqlalchemy import ColumnElement, and_, exists, false, func, or_, select, type_coerce
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.chat.lookup import contact_index
from app.config import get_settings
from app.models import (
    Customer,
    CustomerPii,
    DataQualityIssue,
    ImportBatch,
    Report,
    ResearchRun,
    SocialAccount,
)
from app.pii.crypto import cipher_for
from app.research.jewelry import TRADE_TOPICS
from app.web.owners import names as owner_names
from app.web.owners import owner_filter, people

PAGE_SIZE = 100
BOARD_CARDS = 50  # per column; the table shows everything
FILTERS: dict[str, str] = {
    "all": "All",
    "reports": "Ready to call",
    "review": "Needs your decision",
    "not_started": "Not started",
    "failed": "Failed",
    "needs_fix": "Needs fixing",
}
SORTS: dict[str, str] = {
    "priority": "Best fit first",
    "name": "Name",
    "quality": "Needs attention first",
    "row": "File order",
    "recent": "Recently researched",
}
_DEFAULTS: dict[str, object] = {
    "q": "", "show": "all", "sort": "priority", "page": 1, "issue": "", "view": "table",
    "trade": (), "owner": "",
}  # fmt: skip


def _latest_status() -> ColumnElement[str]:
    return (
        select(ResearchRun.status)
        .where(ResearchRun.customer_id == Customer.id)
        .order_by(ResearchRun.created_at.desc())
        .limit(1)
        .correlate(Customer)
        .scalar_subquery()
    )


def review_filter() -> ColumnElement[bool]:
    """Waiting on a person: the run stopped for review, the website needs a decision, or no
    website was found and there is no briefing yet. A customer with no website but a briefing
    from the record is ready to call, not waiting (Finn's list counted 90 instead of 35).
    Never NULL (a customer without a run has no latest status), so it can be negated."""
    return or_(func.coalesce(_latest_status() == "review", false()), website_waiting())


def website_waiting() -> ColumnElement[bool]:
    """A website question that holds the customer up: a likely site to confirm, or no site
    and no briefing yet. A customer with no site but a briefing from the record is optional
    on the Review page, not waiting (Finn's Review tab said 47 with nothing to decide)."""
    return or_(
        Customer.website_status == "review",
        and_(
            Customer.website_status == "missing",
            ~exists().where(Report.customer_id == Customer.id),
        ),
    )


def status_filter(name: str) -> ColumnElement[bool] | None:
    latest = _latest_status()
    return {
        "reports": exists().where(Report.customer_id == Customer.id),
        "review": review_filter(),
        "failed": latest == "failed",
        "needs_fix": Customer.status == "needs_fix",
        "not_started": ~exists().where(ResearchRun.customer_id == Customer.id),
    }.get(name)


def search_filter(q: str, db: Session | None = None) -> ColumnElement[bool]:
    """Company, place, website or A/c ID contains the text. With a session, an exact email or
    mobile number also finds the customer, through the vault's blind indexes (D91); the typed
    value itself is never stored or compared in plain text."""
    like = f"%{q.strip()}%"
    found = [
        Customer.company_name.ilike(like),
        Customer.city.ilike(like),
        Customer.country.ilike(like),
        Customer.business_domain.ilike(like),
        Customer.resolved_website.ilike(like),
        Customer.external_ref.ilike(like),
    ]
    if db is not None:
        indexes = contact_index(cipher_for(get_settings()), db, q)
        if indexes:
            found.append(
                Customer.id.in_(
                    select(CustomerPii.customer_id).where(
                        or_(
                            CustomerPii.email_bidx.in_(indexes), CustomerPii.phone_bidx.in_(indexes)
                        )
                    )
                )
            )
    return or_(*found)


def trade_filter(keys: Sequence[str]) -> ColumnElement[bool]:
    """Customers whose saved trade topics include every one of `keys` (D74)."""
    # The column is generic JSON (JSONB on Postgres): coerce so `contains` is `@>`, not LIKE.
    return type_coerce(Customer.priority_parts, JSONB).contains({"trade": list(keys)})


def issue_filter(code: str) -> ColumnElement[bool]:
    return exists().where(
        DataQualityIssue.customer_id == Customer.id,
        DataQualityIssue.code == code,
        DataQualityIssue.resolved.is_(False),
    )


@dataclass
class CustomerPage:
    customers: Sequence[Customer]
    total: int
    page: int
    pages: int
    q: str
    show: str
    sort: str
    issue: str
    filter_counts: dict[str, int]
    link: Callable[..., str]
    trade: tuple[str, ...] = ()
    trade_counts: dict[str, int] = field(default_factory=dict[str, int])
    state: str = ""  # the filters as a query string, without page or view: what a saved view keeps
    owner: str = ""  # "", "me", "none" or a person's id (D82)
    owner_names: dict[uuid.UUID, str] = field(default_factory=dict[uuid.UUID, str])
    people: list[tuple[uuid.UUID, str]] = field(default_factory=list[tuple[uuid.UUID, str]])
    trade_topics: dict[str, str] = field(default_factory=lambda: TRADE_TOPICS)
    latest_runs: dict[uuid.UUID, ResearchRun] = field(default_factory=dict[uuid.UUID, ResearchRun])
    profiles: dict[uuid.UUID, list[SocialAccount]] = field(
        default_factory=dict[uuid.UUID, list[SocialAccount]]
    )
    reports: dict[uuid.UUID, int] = field(default_factory=dict[uuid.UUID, int])
    list_names: dict[uuid.UUID, str] = field(default_factory=dict[uuid.UUID, str])
    page_size: int = PAGE_SIZE
    view: str = "table"
    filters: dict[str, str] = field(default_factory=lambda: FILTERS)
    sorts: dict[str, str] = field(default_factory=lambda: SORTS)

    @property
    def first(self) -> int:
        return (self.page - 1) * self.page_size + 1 if self.customers else 0

    @property
    def last(self) -> int:
        return (self.page - 1) * self.page_size + len(self.customers)


def load_page(
    db: Session,
    *,
    scope: Sequence[ColumnElement[bool]],
    base_url: str,
    anchor: str = "customers",
    q: str = "",
    show: str = "all",
    sort: str = "priority",
    page: int = 1,
    issue: str = "",
    view: str = "table",
    trade: Sequence[str] = (),
    owner: str = "",
    me: uuid.UUID | None = None,
) -> CustomerPage:
    show = show if show in FILTERS else "all"
    sort = sort if sort in SORTS else "priority"
    trade = tuple(key for key in TRADE_TOPICS if key in trade)  # known keys, one order
    searched = [*scope, *([search_filter(q, db)] if q.strip() else [])]
    if issue:
        searched.append(issue_filter(issue))
    owned = owner_filter(owner, me)
    if owned is None:
        owner = ""
    else:
        searched.append(owned)
    # Each chip's count: customers left if that chip were on, beside the others chosen.
    unchosen = [*searched, *([s] if (s := status_filter(show)) is not None else [])]
    trade_counts = {
        key: db.scalar(
            select(func.count())
            .select_from(Customer)
            .where(*unchosen, trade_filter(sorted({*trade, key})))
        )
        or 0
        for key in TRADE_TOPICS
    }
    if trade:
        searched.append(trade_filter(trade))

    def count(extra: ColumnElement[bool] | None) -> int:
        conditions = [*searched, *([extra] if extra is not None else [])]
        return db.scalar(select(func.count()).select_from(Customer).where(*conditions)) or 0

    filter_counts = {key: count(status_filter(key)) for key in FILTERS}
    chosen = status_filter(show)
    total = filter_counts[show]
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(page, 1), pages)
    last_run = (
        select(func.max(ResearchRun.created_at))
        .where(ResearchRun.customer_id == Customer.id)
        .correlate(Customer)
        .scalar_subquery()
    )
    order = {
        "priority": (
            Customer.priority_score.desc().nulls_last(),
            Customer.company_name.is_(None),
            func.lower(Customer.company_name),
            Customer.source_row,
        ),
        "name": (
            Customer.company_name.is_(None),
            func.lower(Customer.company_name),
            Customer.source_row,
        ),
        "quality": (Customer.quality_score, Customer.source_row),
        "row": (Customer.source_row,),
        "recent": (last_run.desc().nulls_last(), func.lower(Customer.company_name)),
    }[sort]
    customers = db.scalars(
        select(Customer)
        .where(*searched, *([chosen] if chosen is not None else []))
        .order_by(*order)
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    ).all()
    ids = [c.id for c in customers]

    def link(**changes: object) -> str:
        params: dict[str, object] = {
            "q": q,
            "show": show,
            "sort": sort,
            "page": page,
            "issue": issue,
            "view": view,
            "trade": trade,
            "owner": owner,
        }
        params |= changes
        params["trade"] = tuple(params["trade"])  # pyright: ignore[reportArgumentType]
        query = urlencode({k: v for k, v in params.items() if v != _DEFAULTS[k]}, doseq=True)
        return base_url + (f"?{query}" if query else "") + (f"#{anchor}" if anchor else "")

    filters = {"q": q, "show": show, "sort": sort, "issue": issue, "trade": trade, "owner": owner}
    state = urlencode({k: v for k, v in filters.items() if v != _DEFAULTS[k]}, doseq=True)

    result = CustomerPage(
        customers=customers, total=total, page=page, pages=pages, q=q, show=show, sort=sort,
        issue=issue, filter_counts=filter_counts, link=link, view=view,
        trade=trade, trade_counts=trade_counts, state=state, owner=owner, people=people(db),
    )  # fmt: skip
    result.owner_names = owner_names(db, [c.owner_id for c in customers])
    if not ids:
        return result
    for run in db.scalars(
        select(ResearchRun).where(ResearchRun.customer_id.in_(ids)).order_by(ResearchRun.created_at)
    ):
        result.latest_runs[run.customer_id] = run
    for account in db.scalars(
        select(SocialAccount)
        .where(SocialAccount.customer_id.in_(ids), SocialAccount.status != "rejected")
        .order_by(SocialAccount.platform)
    ):
        result.profiles.setdefault(account.customer_id, []).append(account)
    result.reports = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(Report.customer_id, func.max(Report.version))
            .where(Report.customer_id.in_(ids))
            .group_by(Report.customer_id)
        ).all()
    )
    batch_ids = {c.batch_id for c in customers}
    result.list_names = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(ImportBatch.id, ImportBatch.file_name).where(ImportBatch.id.in_(batch_ids))
        ).all()
    )
    return result


def matching_ids(
    db: Session,
    *,
    scope: Sequence[ColumnElement[bool]],
    q: str = "",
    show: str = "all",
    issue: str = "",
    trade: Sequence[str] = (),
    owner: str = "",
    me: uuid.UUID | None = None,
    limit: int = 5000,
) -> list[uuid.UUID]:
    """Every customer the table's filters match, best fit first: what "Export" downloads
    (D80), not just the page on screen."""
    where = [*scope, *([search_filter(q, db)] if q.strip() else [])]
    if issue:
        where.append(issue_filter(issue))
    keys = tuple(key for key in TRADE_TOPICS if key in trade)
    if keys:
        where.append(trade_filter(keys))
    owned = owner_filter(owner, me)
    if owned is not None:
        where.append(owned)
    chosen = status_filter(show if show in FILTERS else "all")
    if chosen is not None:
        where.append(chosen)
    return list(
        db.scalars(
            select(Customer.id)
            .where(*where)
            .order_by(Customer.priority_score.desc().nulls_last(), Customer.source_row)
            .limit(limit)
        )
    )


@dataclass
class BoardColumn:
    customers: Sequence[Customer]
    total: int


@dataclass
class Board:
    """A list as a pipeline: still to research, waiting for a decision, ready to call."""

    to_research: BoardColumn
    decide: BoardColumn
    ready: BoardColumn
    no_briefing: int
    needs_fix: int
    latest_runs: dict[uuid.UUID, ResearchRun] = field(default_factory=dict[uuid.UUID, ResearchRun])


def load_board(db: Session, *, batch_id: uuid.UUID) -> Board:
    has_report = exists().where(Report.customer_id == Customer.id)
    latest = _latest_status()
    review = review_filter()
    base = [Customer.batch_id == batch_id, Customer.status != "merged"]
    pending = or_(latest.in_(("queued", "running")), latest.is_(None))
    columns = {
        "to_research": (
            [~has_report, Customer.status == "ready", pending, ~review],
            (Customer.source_row,),
        ),
        "decide": (
            [~has_report, review],
            (Customer.website_confidence.desc().nulls_last(), Customer.source_row),
        ),
        "ready": (
            [has_report],
            (Customer.priority_score.desc().nulls_last(), func.lower(Customer.company_name)),
        ),
    }
    built: dict[str, BoardColumn] = {}
    for name, (where, order) in columns.items():
        conditions = [*base, *where]
        built[name] = BoardColumn(
            customers=db.scalars(
                select(Customer).where(*conditions).order_by(*order).limit(BOARD_CARDS)
            ).all(),
            total=db.scalar(select(func.count()).select_from(Customer).where(*conditions)) or 0,
        )
    no_briefing = db.scalar(
        select(func.count())
        .select_from(Customer)
        .where(*base, ~has_report, ~review, latest.in_(("failed", "cancelled", "done", "partial")))
    )
    needs_fix = db.scalar(
        select(func.count()).select_from(Customer).where(*base, Customer.status == "needs_fix")
    )
    board = Board(
        to_research=built["to_research"], decide=built["decide"], ready=built["ready"],
        no_briefing=no_briefing or 0, needs_fix=needs_fix or 0,
    )  # fmt: skip
    ids = [c.id for col in (board.to_research, board.decide) for c in col.customers]
    for run in db.scalars(
        select(ResearchRun).where(ResearchRun.customer_id.in_(ids)).order_by(ResearchRun.created_at)
    ):
        board.latest_runs[run.customer_id] = run
    return board
