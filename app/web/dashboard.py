"""The dashboard (D68): home for admins and leads. Key figures, how the newest list stands,
fit scores and spend as charts, what waits on someone, and recent activity.

Everything is read from the account's own data through the request's tenant session; nothing
is estimated or invented. Charts are laid out here (plain numbers in, SVG geometry out) so the
template only draws them and the arithmetic can be tested.
"""

import datetime as dt
import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.orm import Session

from app.fmt import inr
from app.models import (
    AuditLog,
    CallLog,
    Customer,
    ImportBatch,
    Report,
    SocialAccount,
    SocialPost,
    Tenant,
    User,
)
from app.ops.costs import by_day
from app.research.budget import month_spent
from app.web.call_queue import ListProgress, due_follow_ups, latest_list_progress
from app.web.customer_table import status_filter, website_waiting

ACTIVITY_LIMIT = 8
SPEND_DAYS = 14
PERIODS = (7, 30, 90)  # the Dashboard's period control (D78): briefings, calls and spend
FIT_BUCKETS = ((0, 19), (20, 39), (40, 59), (60, 79), (80, 100))
STRONG_FIT = 60

# Chart frame (SVG user units; the SVG scales to its card through viewBox).
CHART_W, CHART_H = 560, 210
PLOT_LEFT, PLOT_RIGHT, PLOT_TOP, PLOT_BOTTOM = 40, 550, 16, 170


@dataclass
class Bar:
    x: float
    y: float
    w: float
    h: float
    value_label: str
    title: str
    tone: str  # "accent" | "positive" | "empty"


@dataclass
class Chart:
    label: str  # the chart in words, for screen readers
    bars: list[Bar]
    grid: list[tuple[float, str]]  # y and its tick label
    x_labels: list[tuple[float, str]]
    show_values: bool
    rows: list[tuple[str, str]]  # the same numbers as a table


@dataclass
class Task:
    label: str
    detail: str
    count: int
    href: str | None
    tone: str  # "done" | "todo" | "running" | "optional"


@dataclass
class Activity:
    at: dt.datetime
    text: str
    tone: str  # "accent" | "positive" | ""


@dataclass
class Dashboard:
    customers: int
    ready: int
    briefings_recent: int  # written in the last `days` days
    waiting: int
    spent: Decimal
    budget: Decimal
    latest: ListProgress | None
    websites: dict[str, int]
    profiles: int
    posts: int
    fit: Chart
    strong: int
    spend: Chart
    spend_total: Decimal
    calls_recent: dict[str, int] = field(default_factory=dict[str, int])  # outcome -> count
    days: int = 7
    tasks: list[Task] = field(default_factory=list[Task])
    activity: list[Activity] = field(default_factory=list[Activity])

    @property
    def budget_pct(self) -> float:
        return float(100 * self.spent / self.budget) if self.budget > 0 else 0.0


def _customers(db: Session, *where: ColumnElement[bool]) -> int:
    return (
        db.scalar(
            select(func.count()).select_from(Customer).where(Customer.status != "merged", *where)
        )
        or 0
    )


def load_dashboard(
    db: Session, tenant_id: uuid.UUID, *, now: dt.datetime | None = None, days: int = 7
) -> Dashboard:
    now = now or dt.datetime.now(dt.UTC)
    days = days if days in PERIODS else 7
    since = now - dt.timedelta(days=days)
    live = Customer.status != "merged"
    has_report = exists().where(Report.customer_id == Customer.id)

    tenant = db.get(Tenant, tenant_id)
    latest = latest_list_progress(db)
    scope = [live] + ([Customer.batch_id == latest.batch.id] if latest else [])
    websites: dict[str, int] = dict(
        db.execute(  # pyright: ignore[reportArgumentType]
            select(Customer.website_status, func.count())
            .where(*scope)
            .group_by(Customer.website_status)
        ).all()
    )
    in_scope = select(Customer.id).where(*scope)
    accepted = (SocialAccount.status == "accepted", SocialAccount.customer_id.in_(in_scope))
    profiles = db.scalar(select(func.count()).select_from(SocialAccount).where(*accepted)) or 0
    posts = (
        db.scalar(
            select(func.count())
            .select_from(SocialPost)
            .join(SocialAccount, SocialAccount.id == SocialPost.account_id)
            .where(*accepted)
        )
        or 0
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
    websites_waiting = _customers(db, website_waiting())
    scores = db.scalars(select(Customer.priority_score).where(live, has_report)).all()
    fit, strong = fit_chart(scores)
    per_day = spend_by_day(db, now, days)
    spend = spend_chart(per_day)

    return Dashboard(
        customers=_customers(db),
        ready=_customers(db, has_report, Customer.suppressed.is_(False)),  # opted out: not callable
        briefings_recent=db.scalar(
            select(func.count(func.distinct(Report.customer_id))).where(Report.created_at >= since)
        )
        or 0,
        waiting=websites_waiting + profiles_waiting,
        spent=month_spent(db, tenant_id),
        budget=tenant.monthly_budget_inr if tenant else Decimal(0),
        latest=latest,
        websites=websites,
        profiles=profiles,
        posts=posts,
        fit=fit,
        strong=strong,
        spend=spend,
        spend_total=sum((v for _, v in per_day), Decimal(0)),
        calls_recent=dict(
            db.execute(  # pyright: ignore[reportArgumentType]
                select(CallLog.outcome, func.count())
                .where(CallLog.created_at >= since)
                .group_by(CallLog.outcome)
            ).all()
        ),
        days=days,
        tasks=_tasks(db, websites_waiting, profiles_waiting),
        activity=recent_activity(db, tenant_id, limit=ACTIVITY_LIMIT),
    )


def _task(label: str, n: int, href: str, todo: str, clear: str) -> Task:
    return Task(label, todo if n else clear, n, href if n else None, "todo" if n else "done")


def _tasks(db: Session, websites: int, profiles: int) -> list[Task]:
    failed = status_filter("failed")
    researching = (
        db.scalar(
            select(func.count())
            .select_from(ImportBatch)
            .where(ImportBatch.research_status == "running")
        )
        or 0
    )
    optional = _customers(
        db, Customer.website_status == "missing", exists().where(Report.customer_id == Customer.id)
    )
    follow_ups = len(due_follow_ups(db))  # what the queue's follow-ups show (feat-6)
    tasks = [
        _task(
            "Follow-ups due",
            follow_ups,
            "/queue",
            "Customers you said you would call back",
            "None due today",
        ),
        _task(
            "Websites to confirm",
            websites,
            "/review/websites",
            "Research waits for your answer",
            "Nothing waiting",
        ),
        _task(
            "Social profiles to check",
            profiles,
            "/review/profiles",
            "Accepted profiles feed the briefing",
            "Nothing waiting",
        ),
        _task(
            "Failed research",
            _customers(db, failed) if failed is not None else 0,
            "/customers?show=failed",
            "Try these customers again",
            "No failures",
        ),
        _task(
            "Rows that need fixing",
            _customers(db, Customer.status == "needs_fix"),
            "/customers?show=needs_fix",
            "Fix the file's data to research them",
            "Nothing to fix",
        ),
    ]
    if researching:
        tasks.insert(
            0,
            Task(
                "Lists researching",
                "Briefings appear as they finish",
                researching,
                "/batches",
                "running",
            ),
        )
    if optional:
        tasks.append(
            Task(
                "Customers without a website",
                "Optional: paste a website for a full briefing",
                optional,
                "/review/websites",
                "optional",
            )
        )
    return tasks


# --- charts --------------------------------------------------------------------------------


def nice_ceiling(value: float, ticks: int = 3) -> float:
    """The smallest round axis top at or above `value`, split into `ticks` even steps."""
    if value <= 0:
        return float(ticks)
    raw = value / ticks
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 1.5, 2, 2.5, 3, 5, 10) if m * power >= raw)
    return round(step * ticks, 6)


def _tick(value: float) -> str:
    return f"{value:.0f}" if value == int(value) else f"{value:.1f}"


def _axis(top: float) -> list[tuple[float, str]]:
    """Four gridlines (0 and three steps up to `top`), bottom first."""
    span = PLOT_BOTTOM - PLOT_TOP
    return [(round(PLOT_BOTTOM - span * i / 3, 1), _tick(top * i / 3)) for i in range(4)]


def _bars(
    values: Sequence[float], top: float, width_share: float
) -> list[tuple[float, float, float, float]]:
    slot = (PLOT_RIGHT - PLOT_LEFT) / max(len(values), 1)
    w = slot * width_share
    span = PLOT_BOTTOM - PLOT_TOP
    out: list[tuple[float, float, float, float]] = []
    for i, v in enumerate(values):
        h = span * v / top if top else 0
        out.append(
            (
                round(PLOT_LEFT + slot * i + (slot - w) / 2, 1),
                round(PLOT_BOTTOM - h, 1),
                round(w, 1),
                round(h, 1),
            )
        )
    return out


def fit_chart(scores: Sequence[int | None]) -> tuple[Chart, int]:
    counts = [sum(1 for s in scores if s is not None and lo <= s <= hi) for lo, hi in FIT_BUCKETS]
    top = nice_ceiling(max(counts, default=0))
    names = [f"{lo} to {hi}" for lo, hi in FIT_BUCKETS]  # ranges read "60 to 79" (DESIGN.md)
    bars = [
        Bar(
            x,
            y,
            w,
            h,
            str(n),
            f"Fit {name}: {n} customer{'s' if n != 1 else ''}",
            "positive" if lo >= STRONG_FIT else "accent",
        )
        for (x, y, w, h), n, name, (lo, _) in zip(
            _bars(counts, top, 0.55), counts, names, FIT_BUCKETS, strict=True
        )
    ]
    chart = Chart(
        label="Customers by fit score: "
        + ", ".join(f"{name}: {n}" for name, n in zip(names, counts, strict=True)),
        bars=bars,
        grid=_axis(top),
        x_labels=[(b.x + b.w / 2, name) for b, name in zip(bars, names, strict=True)],
        show_values=True,
        rows=[(name, str(n)) for name, n in zip(names, counts, strict=True)],
    )
    return chart, sum(n for n, (lo, _) in zip(counts, FIT_BUCKETS, strict=True) if lo >= STRONG_FIT)


def spend_by_day(
    db: Session, now: dt.datetime, days: int = SPEND_DAYS
) -> list[tuple[dt.date, Decimal]]:
    """Model and source spend per UTC day for the last `days` days, zeros included."""
    start = (now - dt.timedelta(days=days - 1)).date()
    spent = {u.name: u.cost_inr for u in by_day(db, dt.datetime.combine(start, dt.time(), dt.UTC))}
    return [
        (day, Decimal(spent.get(day.isoformat(), 0)))
        for day in (start + dt.timedelta(days=i) for i in range(days))
    ]


def spend_chart(days: Sequence[tuple[dt.date, Decimal]]) -> Chart:
    values = [float(v) for _, v in days]
    top = nice_ceiling(max(values, default=0))
    bars = [
        Bar(
            x,
            y if h >= 2 else PLOT_BOTTOM - 2,
            w,
            h if h >= 2 else 2,
            inr(v),
            f"{day.day} {day:%b}: {inr(v)}",
            "accent" if v > 0 else "empty",
        )
        for (x, y, w, h), v, (day, _) in zip(_bars(values, top, 0.55), values, days, strict=True)
    ]
    last = len(bars) - 1
    picks = sorted({0, last // 2, last}) if bars else []
    busiest = max(range(len(values)), key=lambda i: values[i]) if values else 0
    peak = days[busiest][0] if days else None
    return Chart(
        label=(
            f"Research spend per day over {len(days)} days"
            + (
                f", highest {inr(values[busiest])} on {peak.day} {peak:%b}"
                if peak and any(values)
                else ", none"
            )
        ),
        bars=bars,
        grid=_axis(top),
        x_labels=[(bars[i].x + bars[i].w / 2, f"{days[i][0].day} {days[i][0]:%b}") for i in picks],
        show_values=False,
        rows=[(f"{d.day} {d:%b}", inr(v)) for d, v in days],
    )


# --- activity ------------------------------------------------------------------------------

# Audit actions worth showing a team, in plain words. Anything else (sign-ins, contact views,
# exports) stays in the audit log only; IP addresses and details are never shown.
_ACTIONS: dict[str, tuple[str, str, str]] = {
    # action: (one, many with {n}, tone)
    "batch.imported": ("imported a list", "imported {n} lists", "accent"),
    "research.started": ("started research on a list", "started research on {n} lists", "accent"),
    "website.confirm": ("confirmed a website", "confirmed {n} websites", ""),
    "website.reject": ("rejected a website", "rejected {n} websites", ""),
    "website.set_url": ("added a website", "added {n} websites", ""),
    "profile.accepted": ("accepted a social profile", "accepted {n} social profiles", ""),
    "profile.rejected": ("rejected a social profile", "rejected {n} social profiles", ""),
    "profile.added": ("added a social profile", "added {n} social profiles", ""),
    "product_profile.saved": ("saved the product list", "saved the product list", ""),
    "report.regenerate": ("rewrote a briefing", "rewrote {n} briefings", "accent"),
    "research.after_profile": (
        "refreshed a briefing with new profiles",
        "refreshed {n} briefings with new profiles",
        "positive",
    ),
    "research.auto_refresh": (
        "refreshed a briefing with new posts",
        "refreshed {n} briefings with new posts",
        "positive",
    ),
    "user.created": ("added a team member", "added {n} team members", ""),
    "call.logged": ("logged a call", "logged {n} calls", "accent"),
}

# Review decisions read as one session ("accepted 11 and rejected 15 social profiles"), not a
# line per click: action -> (session, verb, noun).
_SESSIONS: dict[str, tuple[str, str, str]] = {
    "profile.accepted": ("profiles", "accepted", "social profile"),
    "profile.rejected": ("profiles", "rejected", "social profile"),
    "profile.added": ("profiles", "added", "social profile"),
    "website.confirm": ("websites", "confirmed", "website"),
    "website.reject": ("websites", "rejected", "website"),
    "website.set_url": ("websites", "added", "website"),
}


def _describe(run: Sequence[AuditLog]) -> tuple[str, str]:
    """What a run of rows did, in words, and its tone."""
    first = run[0].action
    if first in _SESSIONS:
        counts: dict[str, int] = {}
        for row in run:
            verb = _SESSIONS[row.action][1]
            counts[verb] = counts.get(verb, 0) + 1
        noun = _SESSIONS[first][2]
        said = [f"{verb} {n}" for verb, n in counts.items()]
        parts = said[0] if len(said) == 1 else ", ".join(said[:-1]) + " and " + said[-1]
        return f"{parts} {noun}{'s' if len(run) > 1 or sum(counts.values()) > 1 else ''}", ""
    one, many, tone = _ACTIONS[first]
    return (one if len(run) == 1 else many.format(n=len(run))), tone


def recent_activity(db: Session, tenant_id: uuid.UUID, *, limit: int) -> list[Activity]:
    """The latest whitelisted actions; repeats by the same person within an hour merged."""
    names = {
        u.id: u.display_name or u.email.split("@")[0]
        for u in db.scalars(select(User).where(User.tenant_id == tenant_id))
    }
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.tenant_id == tenant_id, AuditLog.action.in_(list(_ACTIONS)))
        .order_by(AuditLog.created_at.desc())
        .limit(400)
    ).all()
    out: list[Activity] = []
    run: list[AuditLog] = []

    def flush() -> None:
        if not run:
            return
        who = names.get(run[0].user_id, "The tool") if run[0].user_id else "The tool"
        what, tone = _describe(run)
        out.append(Activity(at=run[0].created_at, text=f"{who} {what}", tone=tone))

    def kind(row: AuditLog) -> str:
        return _SESSIONS[row.action][0] if row.action in _SESSIONS else row.action

    for row in rows:
        if run and (
            kind(row) != kind(run[0])
            or row.user_id != run[0].user_id
            or run[-1].created_at - row.created_at > dt.timedelta(hours=1)
        ):
            flush()
            run = []
            if len(out) >= limit:
                break
        run.append(row)
    if len(out) < limit:
        flush()
    return out[:limit]
