"""Notification centre (D79): what needs a person (tasks) and what happened (alerts), worked
out from data the tool already keeps, so nothing is stored twice. The bell's panel loads it
when opened. "New" means newer than the time this browser last marked everything read (a
cookie), the same per-browser choice as the other interface preferences."""

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.service import AuthContext
from app.fmt import inr
from app.models import Customer, ImportBatch, ResearchRun, SocialAccount
from app.web.call_queue import due_follow_ups
from app.web.deps import budget_warning

SEEN_COOKIE = "ui_seen"
RECENT = dt.timedelta(days=7)
INLINE_DECISIONS = 4  # websites decided right in the panel; the rest on the Review page


@dataclass(frozen=True)
class Note:
    kind: Literal["task", "alert"]
    icon: str
    title: str
    detail: str
    href: str
    at: dt.datetime
    tone: Literal["", "warning", "error", "positive"] = ""
    decide: dict[str, str] = field(default_factory=dict[str, str])  # website Keep/Reject


@dataclass(frozen=True)
class Centre:
    notes: list[Note]
    seen: dt.datetime | None

    def is_new(self, note: Note) -> bool:
        return self.seen is None or note.at > self.seen

    @property
    def new(self) -> int:
        return sum(1 for n in self.notes if self.is_new(n))

    def count(self, kind: str) -> int:
        return sum(1 for n in self.notes if n.kind == kind)


def _n(count: int, word: str) -> str:
    """'1 profile', '3 profiles'."""
    return f"{count} {word}{'' if count == 1 else 's'}"


def _seen(cookies: Mapping[str, str]) -> dt.datetime | None:
    try:
        value = dt.datetime.fromisoformat(cookies.get(SEEN_COOKIE, ""))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)


def _aware(value: dt.datetime | None, fallback: dt.datetime) -> dt.datetime:
    if value is None:
        return fallback
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)


def load(
    db: Session, ctx: AuthContext, cookies: Mapping[str, str], *, now: dt.datetime | None = None
) -> Centre:
    now = now or dt.datetime.now(dt.UTC)
    staff = ctx.role in ("admin", "lead")
    live = Customer.status != "merged"
    notes: list[Note] = []

    if staff:
        to_decide = db.scalars(
            select(Customer)
            .where(live, Customer.website_status == "review")
            .order_by(Customer.updated_at.desc())
        ).all()
        for c in to_decide[:INLINE_DECISIONS]:
            site = (c.resolved_website or "").replace("https://", "").replace("http://", "")
            confidence = (
                f", {round(100 * c.website_confidence)}% match" if c.website_confidence else ""
            )
            notes.append(Note(
                "task", "external", f"Is this {c.company_name or 'the customer'}'s website?",
                f"{site.rstrip('/') or 'A site'}{confidence}", "/review/websites",
                _aware(c.updated_at, now),
                decide={"customer_id": str(c.id), "url": c.resolved_website or ""},
            ))  # fmt: skip
        if len(to_decide) > INLINE_DECISIONS:
            more = len(to_decide) - INLINE_DECISIONS
            notes.append(Note(
                "task", "inbox", f"{more} more website{'s' if more != 1 else ''} to confirm",
                "Decide them side by side with the evidence", "/review/websites",
                _aware(to_decide[INLINE_DECISIONS].updated_at, now),
            ))  # fmt: skip
        profiles, newest = db.execute(
            select(func.count(), func.max(SocialAccount.created_at))
            .select_from(SocialAccount)
            .join(Customer, Customer.id == SocialAccount.customer_id)
            .where(SocialAccount.status == "review", live)
        ).one()
        if profiles:
            notes.append(Note(
                "task", "users", f"{_n(profiles, 'social profile')} to check",
                "Accepted profiles feed the briefing", "/review/profiles", _aware(newest, now),
            ))  # fmt: skip

    # The same follow-ups as the person's queue shows (feat-6): theirs and unassigned ones.
    due = due_follow_ups(db, owner=None if staff else ctx.user_id)
    if due:
        first = min(due)
        notes.append(Note(
            "task", "phone", f"{len(due)} follow-up{'s' if len(due) != 1 else ''} due",
            "Customers you said you would call back", "/queue",
            dt.datetime.combine(first, dt.time(), dt.UTC),
        ))  # fmt: skip

    finished = db.execute(
        select(  # customers, not runs: a customer researched again counts once
            ImportBatch,
            func.max(ResearchRun.finished_at),
            func.count(func.distinct(ResearchRun.customer_id)),
        )
        .join(ResearchRun, ResearchRun.batch_id == ImportBatch.id)
        .where(ImportBatch.research_status.in_(("done", "paused")))
        .group_by(ImportBatch.id)
        .having(func.max(ResearchRun.finished_at) >= now - RECENT)
    ).all()
    for batch, at, runs in finished:
        if batch.research_status == "done":
            notes.append(Note(
                "alert", "check-circle", f"{batch.file_name}: research finished",
                f"{_n(runs, 'customer')} researched; briefings are ready to call",
                f"/batches/{batch.id}", _aware(at, now), "positive",
            ))  # fmt: skip
        else:
            notes.append(Note(
                "alert", "pause", f"{batch.file_name}: research paused",
                batch.research_note or "Resume it from the list when you're ready",
                f"/batches/{batch.id}", _aware(at, now), "warning",
            ))  # fmt: skip

    if staff:
        failed, newest_fail = db.execute(
            select(func.count(), func.max(ResearchRun.finished_at)).where(
                ResearchRun.status == "failed", ResearchRun.finished_at >= now - RECENT
            )
        ).one()
        if failed:
            notes.append(Note(
                "alert", "x-circle", f"Research failed for {_n(failed, 'customer')}",
                "This week; most succeed when tried again", "/customers?show=failed",
                _aware(newest_fail, now), "error",
            ))  # fmt: skip
        budget = budget_warning(ctx.tenant_id)
        if budget:
            month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            notes.append(Note(
                "alert", "alert",
                "Research budget used up" if budget["stopped"]
                else f"{budget['pct']}% of this month's budget used",
                f"{inr(budget['spent'], 0)} of {inr(budget['budget'], 0)}",
                "/admin/settings#budget" if ctx.role == "admin" else "/dashboard",
                month, "error" if budget["stopped"] else "warning",
            ))  # fmt: skip

    notes.sort(key=lambda n: (n.kind != "task", -n.at.timestamp()))
    return Centre(notes, _seen(cookies))
