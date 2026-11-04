"""Getting-started checklist (D77): each step ticks itself off from what has really happened in
the workspace, so nobody is asked to tick a box. Admins and leads see it on the Dashboard, reps
on their call queue. It goes away once every step is done, or when the person hides it (a
cookie, so per browser)."""

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.auth.service import AuthContext
from app.models import AuditLog, CallLog, Feedback, ImportBatch, ResearchRun, Tenant, User
from app.reports.profile import latest_profile

COOKIE = "ui_getting_started"
DECIDED = ("website.confirm", "website.set_url", "website.reject", "profile.accepted",
           "profile.rejected")  # fmt: skip


@dataclass(frozen=True)
class Step:
    label: str
    detail: str
    href: str
    done: bool


@dataclass(frozen=True)
class Checklist:
    steps: tuple[Step, ...]

    @property
    def done(self) -> int:
        return sum(1 for s in self.steps if s.done)

    @property
    def total(self) -> int:
        return len(self.steps)

    @property
    def next(self) -> Step | None:
        return next((s for s in self.steps if not s.done), None)


def _any(db: Session, *where: object) -> bool:
    return bool(db.scalar(select(exists().where(*where))))  # pyright: ignore[reportArgumentType]


def for_user(db: Session, ctx: AuthContext, cookies: Mapping[str, str]) -> Checklist | None:
    """The steps for this person's role, or None when hidden or all done."""
    if cookies.get(COOKIE) == "hidden":
        return None
    upload = Step(
        "Upload a customer list", "An Excel or CSV export from your ERP.", "/batches",
        _any(db, ImportBatch.id.is_not(None)),
    )  # fmt: skip
    research = Step(
        "Start research on it", "Set a spending limit for the list and press Start.", "/batches",
        _any(db, ResearchRun.id.is_not(None)),
    )  # fmt: skip
    review = Step(
        "Decide a first review", "Keep or reject a website the machine was unsure of.",
        "/review/websites", _any(db, AuditLog.action.in_(DECIDED)),
    )  # fmt: skip
    called = _any(db, CallLog.user_id == ctx.user_id)
    if ctx.role == "admin":
        tenant = db.get(Tenant, ctx.tenant_id)
        steps = (
            Step("Set a monthly budget", "Research pauses at the limit, so spend never surprises.",
                 "/admin/settings#budget", bool(tenant and tenant.monthly_budget_inr > 0)),
            Step("Add your products", "Briefings suggest which of them to offer each customer.",
                 "/admin/product-profile", latest_profile(db) is not None),
            upload, research, review,
            Step("Invite a rep", "Reps call from the queue with the briefings ready.",
                 "/admin/users", _any(db, User.role == "rep", User.active.is_(True))),
        )  # fmt: skip
    elif ctx.role == "lead":
        steps = (
            upload, research, review,
            Step("Log a first call", "Open the call queue, call the best fit and log how it went.",
                 "/queue", called),
        )  # fmt: skip
    else:
        me = db.get(User, ctx.user_id)
        steps = (
            Step("Turn on two-step sign-in", "A code from your phone keeps customer details safe.",
                 "/account/2fa", bool(me and me.totp_enabled_at)),
            Step("Log your first call", "Start at the top of your queue; press 1 to 6 to log it.",
                 "/queue", called),
            Step("Mark a fact useful or wrong", "On a briefing's Evidence tab; it helps research.",
                 "/queue", _any(db, Feedback.user_id == ctx.user_id)),
        )  # fmt: skip
    checklist = Checklist(steps)
    return None if checklist.next is None else checklist
