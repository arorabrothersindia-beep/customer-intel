import datetime as dt
import hashlib
import hmac
import re
import uuid
from collections.abc import Callable, Generator
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.service import AuthContext, resolve_session
from app.config import Settings, get_settings
from app.db.session import system_session, tenant_session
from app.fmt import greet, inr, local, name_case
from app.localtime import local_time, opens_for_team
from app.models import Customer, Role, SocialAccount, Tenant, User
from app.pii.crypto import PiiCipher, cipher_for
from app.reports.call_plan import build_plan, plan_text
from app.reports.summary import as_text
from app.research.jewelry import TRADE_TONES, TRADE_TOPICS
from app.research.snapshots import logo_data_uri
from app.social.urls import platform_name
from app.web.customer_table import website_waiting
from app.web.help import help_tip
from app.web.history import field_lines
from app.web.website_why import plain_error, record_error, website_why

SESSION_COOKIE = "ci_session"

APP_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = APP_DIR / "static"
templates = Jinja2Templates(directory=APP_DIR / "templates")


@lru_cache(maxsize=64)
def _digest(name: str, mtime_ns: int) -> str:
    return hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:10]


def static_url(name: str) -> str:
    """Cache-busting URL: the version changes whenever the file does (edits show at once)."""
    return f"/static/{name}?v={_digest(name, (STATIC_DIR / name).stat().st_mtime_ns)}"


# Confirmation after an action: the redirect carries a code (never user data), this maps it
# to words. Keys are `done=` values set by the routes.
DONE_MESSAGES: dict[str, str] = {
    "rewrite_started": "Rewriting the report. It usually takes a minute or two.",
    "refresh_started": "Fetching new social posts. The report is rewritten when they're in.",
    "profile_added": "Social profile added.",
    "profile_accept": "Profile accepted. Research continues for that customer.",
    "feedback_removed": "Flag removed.",
    "call_logged": "Sales note saved.",
    "call_removed": "Sales note removed.",
    "profile_reject": "Profile rejected. It won't be used.",
    "website_confirm": "Website confirmed. Research continues for that customer.",
    "website_reject": "Website rejected.",
    "website_set_url": "Website saved. Research continues for that customer.",
    "erasure_requested": "Erasure requested. Complete it below within 30 days.",
    "products_saved": "Products saved as a new version.",
    "user_added": "User added. Share the temporary password privately.",
    "user_updated": "User updated.",
    "role_changed": "Role changed. It applies from their next page.",
    "password_changed": "Password changed. Other devices were signed out.",
    "queued": "{n} customer(s) queued for research.",
    "rewrites_started": "Rewriting {n} report(s). Each takes a minute or two.",
    "erasures_requested": "Erasure requested for {n} customer(s). Complete them within 30 days.",
    "nothing_selected": "Select at least one customer first.",
    "customer_saved": "Customer details saved. Data quality and issues were rechecked.",
    "no_changes": "Nothing changed.",
    "feedback_added": "Thanks, your feedback was saved.",
    "view_saved": "View saved. It's at the top of this table.",
    "view_pinned": "Pinned to the sidebar.",
    "view_unpinned": "Removed from the sidebar.",
    "view_deleted": "View removed.",
    "views_full": "You have 20 saved views. Remove one to save another.",
    "fetch_started": "Fetching the latest details. The profile updates when research finishes.",
    "profiles_decided": "Saved. Accepted pages are used; removed ones never are.",
    "research_not_started": "Research couldn't start for this company. Check its details.",
    "company_deleted": "Company deleted.",
    "delete_busy": "Not deleted: research is running for this company. Try again when it ends.",
    "delete_erasure_open": "Not deleted: an erasure request is open. Complete it on Privacy.",
    "fetch_busy": "Research is already running for this company. Try again when it finishes.",
}
# Codes whose toast reports something that did not happen: shown as an alert, in red.
DONE_FAILED = frozenset({
    "fetch_busy", "nothing_selected", "views_full", "research_not_started", "delete_busy",
    "delete_erasure_open",
})  # fmt: skip

# Undo targets a toast may offer (D77): only these POST routes, so a crafted link cannot point
# the Undo button anywhere else.
_UNDO = re.compile(r"^/(calls/[0-9a-f-]{36}/delete|feedback/[0-9a-f-]{36}/undo)$")


def slugify(text: str | None, fallback: str) -> str:
    """File-name-safe slug: 'Acme Jewels, LLC.xlsx' -> 'acme-jewels-llc-xlsx'."""
    base = "".join(ch if ch.isalnum() else "-" for ch in (text or ""))
    return "-".join(filter(None, base.lower().split("-")))[:60] or fallback


def download_name(subject: str | None, what: str, extension: str) -> str:
    """Readable download names: '<subject>-<what>-<yyyy-mm-dd>.<ext>'."""
    stem = (subject or "").rsplit(".", 1)[0] if subject and "." in subject else subject
    today = dt.date.today().isoformat()
    return f"{slugify(stem, 'export')}-{what}-{today}.{extension}"


def safe_next(value: str, fallback: str, prefix: str = "/") -> str:
    """Only same-site relative paths under `prefix`, so a form can't bounce the user elsewhere.
    No whitespace or control characters: browsers drop them, so "/<tab>/evil.test" became
    "//evil.test" in a link (audit L3)."""
    if any(ord(ch) < 0x21 or ch == "\x7f" for ch in value):
        return fallback
    if value.startswith(prefix) and not value.startswith("//") and "\\" not in value:
        return value
    return fallback


def home_for(role: str) -> str:
    """Where each role starts (D68): sales admins on the dashboard, reps on the customers
    table, best fit first."""
    return "/dashboard" if role == "admin" else "/customers"


def with_done(path: str, code: str, n: int | None = None, undo: str | None = None) -> str:
    """Add a confirmation code to a redirect target, keeping its #anchor last. `undo` is a
    POST route that reverses the action; the toast offers it for a few seconds (D77)."""
    base, _, anchor = path.partition("#")
    sep = "&" if "?" in base else "?"
    extra = f"&n={n}" if n is not None else ""
    if undo and _UNDO.match(undo):
        extra += f"&undo={undo}"
    return f"{base}{sep}done={code}{extra}" + (f"#{anchor}" if anchor else "")


def undo_target(value: str | None) -> str | None:
    return value if value and _UNDO.match(value) else None


def without_done(request: Request) -> str:
    """This page's address without the toast's own parameters: where Undo comes back to."""
    kept = [(k, v) for k, v in request.query_params.multi_items() if k not in ("done", "n", "undo")]
    return request.url.path + (f"?{urlencode(kept)}" if kept else "")


def done_failed(code: str | None) -> bool:
    return code in DONE_FAILED


def done_message(code: str | None, n: str | None = None) -> str | None:
    message = DONE_MESSAGES.get(code or "")
    if message is None:
        return None
    count = int(n) if n and n.isdigit() else 0
    return message.replace("{n}", f"{count:,}").replace("(s)", "" if count == 1 else "s")


def ago(value: dt.datetime | None) -> str:
    """'today', 'yesterday', '15 days ago', '3 months ago': how fresh something is."""
    if value is None:
        return ""
    days = (dt.datetime.now(dt.UTC) - value).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 45:
        return f"{days} days ago"
    if days < 365:
        return f"{round(days / 30)} months ago"
    years = round(days / 365)
    return f"{years} year{'s' if years != 1 else ''} ago"


_ONE_PLURAL = re.compile(r"\b1 ([A-Za-z-]+(?: [A-Za-z-]+)?)\(s\)")
_PLATFORM_WORDS = re.compile(r"\b(Youtube|Linkedin|Tiktok)\b")


def readable(text: str | None) -> str:
    """Stored gaps and fit reasons, tidied for reading: '1 social profile(s)' -> '1 social
    profile', '20 fact(s)' -> '20 facts', 'Youtube' -> 'YouTube'. New text is written that
    way already; this covers what older runs stored."""
    text = _ONE_PLURAL.sub(r"1 \1", text or "").replace("(s)", "s")
    return _PLATFORM_WORDS.sub(lambda m: platform_name(m.group(1)), text)


def place(customer: Any) -> str:
    """Where a customer is, for reading: 'LOS ANGELES' + 'CA' -> 'Los Angeles, CA'. The ERP
    writes cities in capitals; region and country codes stay as codes."""
    city = " ".join(
        w.capitalize() if w.isupper() or w.islower() else w for w in (customer.city or "").split()
    )
    area = getattr(customer, "region", None) or customer.country
    return ", ".join(p for p in (city, area) if p)


def day(value: str | dt.date | dt.datetime | None) -> str:
    """'2025-10-07T…', a datetime or a date -> '7 Oct 2025'."""
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value)
        except ValueError:
            return value[:10]
    if isinstance(value, dt.datetime):  # a moment: shown on the team's calendar
        value = local(value) or value
    # A plain date (a follow-up day) has no time zone and is shown as it is.
    return f"{value.day} {value:%b %Y}"


_TONE_BY_LABEL = {TRADE_TOPICS[k]: tone for k, tone in TRADE_TONES.items()}


def jewel(topic: str | None) -> str:
    """A trade topic's gemstone (D94), by its key ("bridal") or label ("Bridal"); "" for none."""
    if not topic:
        return ""
    return TRADE_TONES.get(topic) or _TONE_BY_LABEL.get(topic, "")


templates.env.filters["ago"] = ago
templates.env.filters["jewel"] = jewel
templates.env.filters["greet"] = greet  # "[contact]" in a spoken line (D103)
templates.env.filters["name_case"] = name_case  # names in capitals, shown in title case (D97)
templates.env.filters["readable"] = readable
templates.env.filters["call_summary_text"] = lambda points, name: as_text(name, points)  # pyright: ignore
templates.env.filters["day"] = day
templates.env.filters["plain_error"] = plain_error  # "HTTP 402" as "the online store ... closed"
templates.env.globals["website_why"] = website_why  # pyright: ignore[reportArgumentType]
templates.env.globals["record_error"] = record_error  # pyright: ignore[reportArgumentType]


def matches(value: object, pattern: str) -> bool:
    """Jinja test: the text starts with a match of `pattern` (D116)."""
    return re.match(pattern, str(value or "")) is not None


templates.env.tests["matches"] = matches  # pyright: ignore[reportArgumentType]
templates.env.filters["inr"] = inr
templates.env.filters["local"] = local  # pyright: ignore[reportArgumentType]
templates.env.globals["platform_name"] = platform_name  # pyright: ignore[reportArgumentType]
templates.env.globals["place"] = place  # pyright: ignore[reportArgumentType]
templates.env.globals["local_time"] = local_time  # pyright: ignore[reportArgumentType]
templates.env.globals["opens_for_team"] = opens_for_team  # pyright: ignore[reportArgumentType]
templates.env.globals["home_for"] = home_for  # pyright: ignore[reportArgumentType]
templates.env.globals["done_message"] = done_message  # pyright: ignore[reportArgumentType]
templates.env.globals["done_failed"] = done_failed  # pyright: ignore[reportArgumentType]
templates.env.globals["field_lines"] = field_lines  # pyright: ignore[reportArgumentType]
templates.env.globals["logo_data_uri"] = logo_data_uri  # pyright: ignore[reportArgumentType]
templates.env.globals["undo_target"] = undo_target  # pyright: ignore[reportArgumentType]
templates.env.globals["without_done"] = without_done  # pyright: ignore[reportArgumentType]
templates.env.globals["static_url"] = static_url  # pyright: ignore[reportArgumentType]  # jinja types globals narrowly
templates.env.globals["help_tip"] = help_tip  # pyright: ignore[reportArgumentType]
templates.env.globals["build_plan"] = build_plan  # pyright: ignore[reportArgumentType]
templates.env.globals["plan_text"] = plan_text  # pyright: ignore[reportArgumentType]


class LoginRequiredError(Exception):
    """Raised for unauthenticated page requests; handled by redirecting to /login."""


class PasswordChangeRequiredError(Exception):
    """Raised when the password was set by someone else; handled by redirecting to change it."""


def get_cipher() -> PiiCipher:
    return cipher_for(get_settings())


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def get_session_auth(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> AuthContext:
    """A signed-in user, before the must-change-password rule. Only for the password pages."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise LoginRequiredError
    with system_session() as db:
        ctx = resolve_session(db, settings, token)
    if ctx is None:
        raise LoginRequiredError
    return ctx


SessionAuth = Annotated[AuthContext, Depends(get_session_auth)]


def get_auth(ctx: SessionAuth) -> AuthContext:
    if ctx.must_change_password:
        raise PasswordChangeRequiredError
    return ctx


Auth = Annotated[AuthContext, Depends(get_auth)]


def get_db(ctx: Auth) -> Generator[Session]:
    with tenant_session(ctx.tenant_id) as db:
        yield db


Db = Annotated[Session, Depends(get_db)]
Cipher = Annotated[PiiCipher, Depends(get_cipher)]
AppSettings = Annotated[Settings, Depends(get_settings)]


def require_role(*roles: Role) -> Callable[[AuthContext], AuthContext]:
    def check(ctx: Auth) -> AuthContext:
        if ctx.role not in roles:
            raise HTTPException(status_code=403, detail="Not allowed for your role")
        return ctx

    return check


async def _check_csrf(request: Request, ctx: AuthContext) -> None:
    form = await request.form()
    sent = form.get("csrf_token")
    if not isinstance(sent, str) or not hmac.compare_digest(sent, ctx.csrf_token):
        raise HTTPException(status_code=403, detail="Form expired; reload the page and retry")


async def verify_csrf(request: Request, ctx: Auth) -> None:
    await _check_csrf(request, ctx)


async def verify_session_csrf(request: Request, ctx: SessionAuth) -> None:
    await _check_csrf(request, ctx)


async def verify_csrf_header(request: Request, ctx: Auth) -> None:
    """For JSON clients: the session's CSRF token in an X-CSRF-Token header."""
    sent = request.headers.get("x-csrf-token", "")
    if not sent or not hmac.compare_digest(sent, ctx.csrf_token):
        raise HTTPException(status_code=403, detail="Missing or wrong X-CSRF-Token header")


Csrf = Depends(verify_csrf)
SessionCsrf = Depends(verify_session_csrf)
CsrfHeader = Depends(verify_csrf_header)


def user_labels(db: Session) -> dict[uuid.UUID, str]:
    """Each user's display name, or their email when they have none."""
    return {i: name or email for i, name, email in db.execute(
        select(User.id, User.display_name, User.email)
    ).all()}  # fmt: skip


def review_waiting(ctx: AuthContext) -> int:
    """Websites and social profiles waiting for this person: the number on the Review link. A
    sales rep counts only the companies they searched (D131)."""
    from app.web.review_scope import mine

    with tenant_session(ctx.tenant_id) as db:
        websites = db.scalar(
            select(func.count())
            .select_from(Customer)
            .where(website_waiting(), Customer.status != "merged", mine(ctx))
        )
        profiles = db.scalar(
            select(func.count())
            .select_from(SocialAccount)
            .join(Customer, Customer.id == SocialAccount.customer_id)
            .where(SocialAccount.status == "review", Customer.status != "merged", mine(ctx))
        )
    return (websites or 0) + (profiles or 0)


def budget_warning(tenant_id: uuid.UUID) -> dict[str, Any] | None:
    """This month's spend once it passes the warning share of the budget, else None."""
    from app.research.budget import month_spent

    with tenant_session(tenant_id) as db:
        tenant = db.get(Tenant, tenant_id)
        if tenant is None or tenant.monthly_budget_inr <= 0:
            return None
        spent = month_spent(db, tenant_id)
    if spent < tenant.monthly_budget_inr * get_settings().monthly_budget_warn_ratio:
        return None
    return {
        "spent": spent,
        "budget": tenant.monthly_budget_inr,
        "pct": min(100, int(100 * spent / tenant.monthly_budget_inr)),
        "stopped": spent >= tenant.monthly_budget_inr,
    }


def pinned_views(ctx: AuthContext) -> list[tuple[str, str]]:
    """(name, link) of this person's pinned saved views, for the sidebar (D80)."""
    from app.web.saved_views import href, mine

    with tenant_session(ctx.tenant_id) as db:
        return [(v.name, href(v)) for v in mine(db, ctx.user_id) if v.pinned]


def render(request: Request, name: str, ctx: AuthContext | None, **context: Any) -> Any:
    staff = ctx is not None and ctx.role == "admin"
    signed_in = ctx is not None
    extras: dict[str, Any] = {
        "review_waiting": review_waiting(ctx) if ctx and signed_in else 0,
        "budget_alert": budget_warning(ctx.tenant_id) if ctx and staff else None,
        "pinned_views": pinned_views(ctx) if ctx and signed_in and not name.startswith("_") else [],
    }
    return templates.TemplateResponse(request, name, {"auth": ctx, **extras, **context})
