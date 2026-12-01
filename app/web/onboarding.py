"""Getting-started checklist (D77): each step ticks itself off from what has really happened in
the workspace, so nobody is asked to tick a box. Sales admins see it on the Dashboard. It
goes away once every step is done, or when the person hides it (a cookie, so per browser)."""

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.auth.service import AuthContext
from app.models import AuditLog, ResearchRun, Tenant, User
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
    """The steps for this person's role, or None when hidden or all done. Reps have none."""
    if cookies.get(COOKIE) == "hidden" or ctx.role != "admin":
        return None
    research = Step(
        "Research a first company", "Search for one on the Dashboard to research it.",
        "/dashboard", _any(db, ResearchRun.id.is_not(None)),
    )  # fmt: skip
    review = Step(
        "Check your first website in Review", "Keep or reject a website Culet was unsure of.",
        "/review/websites", _any(db, AuditLog.action.in_(DECIDED)),
    )  # fmt: skip
    tenant = db.get(Tenant, ctx.tenant_id)
    steps = (
        Step("Set a monthly budget", "Research pauses at the limit, so spend never surprises.",
             "/admin/settings#budget", bool(tenant and tenant.monthly_budget_inr > 0)),
        Step("Add your products", "Briefings suggest which of them to offer each customer.",
             "/admin/product-profile", latest_profile(db) is not None),
        research, review,
        Step("Invite a rep", "Reps read the briefings and log their calls.",
             "/admin/users", _any(db, User.role == "rep", User.active.is_(True))),
    )  # fmt: skip
    checklist = Checklist(steps)
    return None if checklist.next is None else checklist
