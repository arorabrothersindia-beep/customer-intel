"""Research history pages (D117, Luke's spec): Recent Research, and a customer's own
snapshots opened and compared. (Change Detection and Customer History were removed in D121.)

Everything is read from research snapshots (app.research.snapshots, D115) through the request's
tenant session. Every query also names the tenant itself. Logo images are left out of lists;
only a customer's own pages load them.
"""

import datetime as dt
import math
import uuid
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from app.models import Customer, Report, ResearchRun, ResearchSnapshot, User
from app.reports.view import ReportView
from app.research import changes as rules
from app.social.urls import platform_name

PAGE_SIZE = 25
FINISHED = ("done", "partial")


@dataclass
class Page[T]:
    rows: list[T]
    total: int
    page: int
    pages: int


def _page(total: int, page: int, size: int) -> tuple[int, int]:
    pages = max(1, math.ceil(total / size))
    return min(max(page, 1), pages), pages


def user_names(db: Session, tenant_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """Each team member's name, or the first part of their email when they have none."""
    return {
        i: name or email.split("@")[0]
        for i, name, email in db.execute(
            select(User.id, User.display_name, User.email).where(User.tenant_id == tenant_id)
        ).all()
    }


# --- research passes ------------------------------------------------------------------------


@dataclass
class Pass:
    """One research snapshot, as lists show it (no logo bytes)."""

    id: uuid.UUID
    customer_id: uuid.UUID
    company: str
    status: str
    at: dt.datetime
    who: str
    stale: list[str]

    @property
    def stale_labels(self) -> list[str]:
        return [rules.FIELDS[f][0] for f in self.stale if f in rules.FIELDS]


_PASS_COLUMNS = (
    ResearchSnapshot.id,
    ResearchSnapshot.customer_id,
    ResearchSnapshot.status,
    ResearchSnapshot.created_at,
    ResearchSnapshot.requested_by,
    ResearchSnapshot.stale_fields,
    Customer.company_name,
)


def _passes(db: Session, tenant_id: uuid.UUID, rows: Any) -> list[Pass]:
    names = user_names(db, tenant_id)
    out: list[Pass] = []
    for sid, cid, status, at, who, stale, company in rows:
        out.append(
            Pass(
                id=sid,
                customer_id=cid,
                company=company or "(no company name)",
                status=status,
                at=at,
                who=names.get(who, "Someone") if who else "Automatic",
                stale=list(stale or []),
            )
        )
    return out


def _scope(tenant_id: uuid.UUID) -> tuple[ColumnElement[bool], ...]:
    return (
        ResearchSnapshot.tenant_id == tenant_id,
        Customer.tenant_id == tenant_id,
        Customer.status != "merged",
    )


def recent_research(db: Session, tenant_id: uuid.UUID, page: int = 1) -> Page[Pass]:
    """Every research pass, newest first."""
    where = _scope(tenant_id)
    total = (
        db.scalar(
            select(func.count())
            .select_from(ResearchSnapshot)
            .join(Customer, Customer.id == ResearchSnapshot.customer_id)
            .where(*where)
        )
        or 0
    )
    page, pages = _page(total, page, PAGE_SIZE)
    rows = db.execute(
        select(*_PASS_COLUMNS)
        .join(Customer, Customer.id == ResearchSnapshot.customer_id)
        .where(*where)
        .order_by(ResearchSnapshot.created_at.desc(), ResearchSnapshot.id)
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    ).all()
    return Page(_passes(db, tenant_id, rows), total, page, pages)


# --- one customer's snapshots ---------------------------------------------------------------


def customer_passes(db: Session, customer: Customer) -> list[Pass]:
    """This customer's research passes, newest first, without logo bytes."""
    rows = db.execute(
        select(*_PASS_COLUMNS)
        .join(Customer, Customer.id == ResearchSnapshot.customer_id)
        .where(
            ResearchSnapshot.customer_id == customer.id,
            ResearchSnapshot.tenant_id == customer.tenant_id,
        )
        .order_by(ResearchSnapshot.created_at.desc(), ResearchSnapshot.id)
    ).all()
    return _passes(db, customer.tenant_id, rows)


def latest_snapshot(db: Session, customer: Customer) -> ResearchSnapshot | None:
    """The newest snapshot, for the logo and what was kept from earlier research."""
    return db.scalar(
        select(ResearchSnapshot)
        .where(
            ResearchSnapshot.customer_id == customer.id,
            ResearchSnapshot.tenant_id == customer.tenant_id,
        )
        .order_by(ResearchSnapshot.created_at.desc(), ResearchSnapshot.id)
        .limit(1)
    )


def snapshot_of(db: Session, customer: Customer, snapshot_id: uuid.UUID) -> ResearchSnapshot | None:
    snap = db.get(ResearchSnapshot, snapshot_id)
    if snap is None or snap.customer_id != customer.id or snap.tenant_id != customer.tenant_id:
        return None
    return snap


def previous_of(db: Session, snap: ResearchSnapshot) -> ResearchSnapshot | None:
    return db.scalar(
        select(ResearchSnapshot)
        .where(
            ResearchSnapshot.customer_id == snap.customer_id,
            ResearchSnapshot.tenant_id == snap.tenant_id,
            ResearchSnapshot.created_at < snap.created_at,
        )
        .order_by(ResearchSnapshot.created_at.desc())
        .limit(1)
    )


def latest_run(db: Session, customer: Customer) -> ResearchRun | None:
    return db.scalar(
        select(ResearchRun)
        .where(ResearchRun.customer_id == customer.id, ResearchRun.tenant_id == customer.tenant_id)
        .order_by(ResearchRun.created_at.desc())
        .limit(1)
    )


def last_success(db: Session, customer: Customer) -> dt.datetime | None:
    """When research last finished for this customer: its newest snapshot, else the newest
    finished run."""
    at = db.scalar(
        select(func.max(ResearchSnapshot.created_at)).where(
            ResearchSnapshot.customer_id == customer.id,
            ResearchSnapshot.tenant_id == customer.tenant_id,
        )
    )
    if at is not None:
        return at
    return db.scalar(
        select(func.max(func.coalesce(ResearchRun.finished_at, ResearchRun.created_at))).where(
            ResearchRun.customer_id == customer.id,
            ResearchRun.tenant_id == customer.tenant_id,
            ResearchRun.status.in_(FINISHED),
        )
    )


# --- values in words ------------------------------------------------------------------------


def _money(value: Any) -> str:
    return f"${float(value):,.0f}"


def field_lines(field: str, value: Any) -> list[str]:
    """A snapshot value as lines a person reads: a list one item a line, a profile per
    platform, a price range in dollars. Nothing found is an empty list."""
    if value is None or value == "" or value == [] or value == {}:
        return []
    if field == "logo":
        return (
            ["Logo image"]
            if isinstance(value, dict) and cast(dict[str, Any], value).get("hash")
            else []
        )
    if field == "price_range" and isinstance(value, dict):
        p = cast(dict[str, Any], value)
        if p.get("low") is None or p.get("high") is None:
            return []
        typical = f", typically {_money(p['typical'])}" if p.get("typical") is not None else ""
        return [f"{_money(p['low'])} to {_money(p['high'])}{typical}"]
    if field == "google" and isinstance(value, dict):
        g = cast(dict[str, Any], value)
        parts: list[str] = []
        if g.get("rating") is not None:
            parts.append(f"{g['rating']:g} stars")
        if g.get("count") is not None:
            parts.append(f"{int(g['count']):,} reviews")
        if g.get("category"):
            parts.append(str(g["category"]))
        return [", ".join(parts)] if parts else []
    if field == "launches" and isinstance(value, list):
        out: list[str] = []
        for item in cast(list[Any], value):
            if isinstance(item, dict):
                post = cast(dict[str, Any], item)
                out.append(f"{post.get('day', '')}: {post.get('excerpt', '')}".strip(": "))
            else:
                out.append(str(item))
        return out
    if isinstance(value, dict):
        return [
            f"{platform_name(str(k))}: {f'{v:,}' if isinstance(v, int) else v}"
            for k, v in sorted(cast(dict[str, Any], value).items())
        ]
    if isinstance(value, list):
        return [str(x) for x in cast(list[Any], value)]
    if isinstance(value, int) and field == "followers":
        return [f"{value:,}"]
    return [str(value)]


@dataclass
class FieldRow:
    field: str
    label: str
    differs: bool


def compare(older: ResearchSnapshot, newer: ResearchSnapshot) -> list[FieldRow]:
    """Every field side by side, and whether the two differ."""
    rows: list[FieldRow] = []
    for key, (label, _) in rules.FIELDS.items():
        before, after = field_lines(key, older.data.get(key)), field_lines(key, newer.data.get(key))
        differs = (older.logo_png != newer.logo_png) if key == "logo" else before != after
        rows.append(FieldRow(key, label, differs))
    return rows


def snapshot_fields(snap: ResearchSnapshot) -> list[tuple[str, str, list[str]]]:
    """(field, label, lines) for every field of one snapshot."""
    return [
        (key, label, field_lines(key, snap.data.get(key)))
        for key, (label, _) in rules.FIELDS.items()
    ]


# --- the sales brief's "Information to verify" ----------------------------------------------


@dataclass
class ToVerify:
    kind: str  # "inferred" | "need" | "missing"
    text: str
    refs: list[int]
    ask: str | None = None


def to_verify(v: ReportView, trade: dict[str, Any]) -> list[ToVerify]:
    """What a rep should confirm on the call instead of assuming: facts that were inferred
    rather than read word for word, the likely needs (each with its question), and the
    findings research could not make."""
    items: list[ToVerify] = []
    for claims in v.claims_by_field.values():
        for claim in claims:
            if claim.status == "inferred":
                items.append(ToVerify("inferred", claim.text, [claim.number]))
    for opening in cast(list[dict[str, Any]], trade.get("openings") or []):
        if opening.get("inferred"):
            items.append(ToVerify("inferred", f"{opening['title']}: {opening['need']}", []))
    for need in v.likely_needs:
        items.append(ToVerify("need", need["need"].text, need["need"].refs, need["question"].text))
    assessment = v.assessment or {}
    for finding in cast(list[dict[str, Any]], assessment.get("findings") or []):
        if finding.get("status") == "not_available":
            items.append(ToVerify("missing", str(finding.get("label", "")), []))
    return items


def has_report(db: Session, customer_id: uuid.UUID) -> bool:
    return (
        db.scalar(select(Report.id).where(Report.customer_id == customer_id).limit(1)) is not None
    )
