"""Research quality over time (D73): how often people agree with the machine, and where it fails.

The figures behind the feedback loop: Review decisions against what the machine had decided,
fact feedback, model answers, the verbatim-quote rate and the gaps runs leave. Each comes from
records the app already keeps; nothing is estimated. Read per workspace (tenant scope).
"""

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    ChatMessage,
    Claim,
    Customer,
    Evidence,
    Feedback,
    LLMCall,
    ResearchRun,
)

PERIODS = (30, 90)


@dataclass
class TaskRate:
    task: str
    calls: int
    ok: int
    invalid: int
    error: int

    @property
    def ok_rate(self) -> float:
        return self.ok / self.calls if self.calls else 0.0


@dataclass
class ChatQuality:
    """Ask Culet answers (D92): how many failed, who wrote them, what the checks removed."""

    answers: int = 0
    failed: int = 0
    by_model: dict[str, int] = field(default_factory=dict[str, int])
    fact_parts: int = 0
    general_parts: int = 0
    dropped: dict[str, int] = field(default_factory=dict[str, int])
    helpful: int = 0
    wrong: int = 0

    @property
    def failed_rate(self) -> float | None:
        return self.failed / self.answers if self.answers else None

    @property
    def fact_share(self) -> float | None:
        parts = self.fact_parts + self.general_parts
        return self.fact_parts / parts if parts else None

    @property
    def helpful_rate(self) -> float | None:
        rated = self.helpful + self.wrong
        return self.helpful / rated if rated else None


@dataclass
class Quality:
    days: int
    # Websites a person decided in Review: kept the machine's site, entered another, rejected it.
    website_kept: int = 0
    website_corrected: int = 0
    website_rejected: int = 0
    # The machine's own outcome, today, for customers it decided without a person.
    auto_confirmed: int = 0
    in_review: int = 0
    no_site: int = 0
    profile_accepted: int = 0
    profile_rejected: int = 0
    feedback: dict[str, int] = field(default_factory=dict[str, int])
    tasks: list[TaskRate] = field(default_factory=list[TaskRate])
    quotes_found: int = 0
    quotes: int = 0
    gaps: list[tuple[str, int]] = field(default_factory=list[tuple[str, int]])
    runs: int = 0
    chat: ChatQuality = field(default_factory=ChatQuality)

    @property
    def website_decided(self) -> int:
        return self.website_kept + self.website_corrected + self.website_rejected

    @property
    def website_agreement(self) -> float | None:
        """Share of Review decisions where the machine's site was the right one."""
        return self.website_kept / self.website_decided if self.website_decided else None

    @property
    def profile_decided(self) -> int:
        return self.profile_accepted + self.profile_rejected

    @property
    def profile_agreement(self) -> float | None:
        return self.profile_accepted / self.profile_decided if self.profile_decided else None

    @property
    def quote_rate(self) -> float | None:
        return self.quotes_found / self.quotes if self.quotes else None


def _gap_kind(text: str) -> str:
    """'3 social profile(s) awaiting review' and '1 ...' count as one kind of gap. The label
    says "some" where the number was: a literal "N" read as unfinished text (ux-9)."""
    return re.sub(r"\d+", "some", text)[:120]


def report(db: Session, *, days: int, now: dt.datetime | None = None) -> Quality:
    since = (now or dt.datetime.now(dt.UTC)) - dt.timedelta(days=days)
    q = Quality(days=days)

    # A person confirming a site the machine had found keeps it; a person entering a different
    # host corrects it (older entries have no machine record: "set_url" counts as a correction).
    for action, details in db.execute(
        select(AuditLog.action, AuditLog.details).where(
            AuditLog.action.in_(("website.confirm", "website.set_url", "website.reject")),
            AuditLog.created_at >= since,
        )
    ).all():
        info: dict[str, Any] = details or {}
        machine: dict[str, Any] = info.get("machine") or {}
        if action == "website.reject":
            q.website_rejected += 1
        elif action == "website.confirm" or (
            machine.get("host") and machine.get("host") == info.get("host")
        ):
            q.website_kept += 1
        else:
            q.website_corrected += 1
    for action, n in db.execute(
        select(AuditLog.action, func.count())
        .where(
            AuditLog.action.in_(("profile.accepted", "profile.rejected")),
            AuditLog.created_at >= since,
        )
        .group_by(AuditLog.action)
    ).all():
        if action == "profile.accepted":
            q.profile_accepted = n
        else:
            q.profile_rejected = n

    for status, source, n in db.execute(
        select(Customer.website_status, Customer.website_source, func.count())
        .where(Customer.status != "merged")
        .group_by(Customer.website_status, Customer.website_source)
    ).all():
        if source == "manual":
            continue
        if status == "confirmed":
            q.auto_confirmed += n
        elif status == "review":
            q.in_review += n
        elif status in ("missing", "rejected"):
            q.no_site += n

    q.feedback = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(Feedback.verdict, func.count())
            .where(Feedback.created_at >= since)
            .group_by(Feedback.verdict)
        ).all()
    )

    by_task: dict[str, TaskRate] = {}
    for task, status, n in db.execute(
        select(LLMCall.task, LLMCall.status, func.count())
        .where(LLMCall.created_at >= since)
        .group_by(LLMCall.task, LLMCall.status)
    ).all():
        rate = by_task.setdefault(task, TaskRate(task, 0, 0, 0, 0))
        rate.calls += n
        if status == "ok":
            rate.ok += n
        elif status == "invalid":
            rate.invalid += n
        else:
            rate.error += n
    q.tasks = sorted(by_task.values(), key=lambda r: r.task)

    found = func.count().filter(Evidence.quote_found.is_(True))
    row = db.execute(
        select(found, func.count())
        .select_from(Evidence)
        .join(Claim, Claim.id == Evidence.claim_id)
        .where(Evidence.quote.is_not(None), Claim.created_at >= since)
    ).one()
    q.quotes_found, q.quotes = int(row[0]), int(row[1])

    gaps: Counter[str] = Counter()
    for (items,) in db.execute(
        select(ResearchRun.gaps).where(
            ResearchRun.created_at >= since, ResearchRun.status.in_(("done", "partial"))
        )
    ).all():
        q.runs += 1
        listed = cast(list[object], (items or {}).get("items") or [])
        for gap in listed:
            gaps[_gap_kind(str(gap))] += 1
    q.gaps = gaps.most_common(10)
    q.chat = _chat(db, since)
    return q


def _chat(db: Session, since: dt.datetime) -> ChatQuality:
    c = ChatQuality()
    models: Counter[str] = Counter()
    dropped: Counter[str] = Counter()
    for status, body in db.execute(
        select(ChatMessage.status, ChatMessage.body).where(
            ChatMessage.kind == "answer",
            ChatMessage.status.in_(("done", "failed")),
            ChatMessage.created_at >= since,
        )
    ).all():
        b: dict[str, Any] = body or {}
        c.answers += 1
        if status == "failed":
            c.failed += 1
            continue
        models[str(b.get("model") or "unknown")] += 1
        for part in cast(list[dict[str, Any]], b.get("parts") or []):
            if part.get("source") == "facts":
                c.fact_parts += 1
            else:
                c.general_parts += 1
        for reason, n in cast(dict[str, int], b.get("dropped") or {}).items():
            dropped[reason] += int(n)
        if b.get("feedback") == "helpful":
            c.helpful += 1
        elif b.get("feedback") == "wrong":
            c.wrong += 1
    c.by_model = dict(models.most_common())
    c.dropped = dict(dropped.most_common())
    return c
