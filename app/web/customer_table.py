"""The customer table shared by a list page and the all-customers page.

Search, status filters, data-issue filter, sort and pagination all run in the database, so
a 5,000-row list behaves like a 5-row one. Per-row extras (latest run, profiles, report
version) are loaded for the visible page only.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from urllib.parse import urlencode

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.orm import Session

from app.models import Customer, DataQualityIssue, ImportBatch, Report, ResearchRun, SocialAccount

PAGE_SIZE = 100
FILTERS: dict[str, str] = {
    "all": "All",
    "reports": "Report ready",
    "review": "Needs review",
    "failed": "Failed",
    "needs_fix": "Needs fixing",
    "not_started": "Not started",
}
SORTS: dict[str, str] = {
    "name": "Name",
    "quality": "Needs attention first",
    "row": "File order",
    "recent": "Recently researched",
}
_DEFAULTS: dict[str, object] = {"q": "", "show": "all", "sort": "name", "page": 1, "issue": ""}


def _latest_status() -> ColumnElement[str]:
    return (
        select(ResearchRun.status)
        .where(ResearchRun.customer_id == Customer.id)
        .order_by(ResearchRun.created_at.desc())
        .limit(1)
        .correlate(Customer)
        .scalar_subquery()
    )


def status_filter(name: str) -> ColumnElement[bool] | None:
    latest = _latest_status()
    return {
        "reports": exists().where(Report.customer_id == Customer.id),
        "review": or_(latest == "review", Customer.website_status.in_(("review", "missing"))),
        "failed": latest == "failed",
        "needs_fix": Customer.status == "needs_fix",
        "not_started": ~exists().where(ResearchRun.customer_id == Customer.id),
    }.get(name)


def search_filter(q: str) -> ColumnElement[bool]:
    like = f"%{q.strip()}%"
    return or_(
        Customer.company_name.ilike(like),
        Customer.city.ilike(like),
        Customer.country.ilike(like),
        Customer.business_domain.ilike(like),
        Customer.resolved_website.ilike(like),
        Customer.external_ref.ilike(like),
    )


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
    latest_runs: dict[uuid.UUID, ResearchRun] = field(default_factory=dict[uuid.UUID, ResearchRun])
    profiles: dict[uuid.UUID, list[SocialAccount]] = field(
        default_factory=dict[uuid.UUID, list[SocialAccount]]
    )
    reports: dict[uuid.UUID, int] = field(default_factory=dict[uuid.UUID, int])
    list_names: dict[uuid.UUID, str] = field(default_factory=dict[uuid.UUID, str])
    page_size: int = PAGE_SIZE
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
    sort: str = "name",
    page: int = 1,
    issue: str = "",
) -> CustomerPage:
    show = show if show in FILTERS else "all"
    sort = sort if sort in SORTS else "name"
    searched = [*scope, *([search_filter(q)] if q.strip() else [])]
    if issue:
        searched.append(issue_filter(issue))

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
        }
        params |= changes
        query = urlencode({k: v for k, v in params.items() if v != _DEFAULTS[k]})
        return base_url + (f"?{query}" if query else "") + (f"#{anchor}" if anchor else "")

    result = CustomerPage(
        customers=customers, total=total, page=page, pages=pages, q=q, show=show, sort=sort,
        issue=issue, filter_counts=filter_counts, link=link,
    )  # fmt: skip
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
