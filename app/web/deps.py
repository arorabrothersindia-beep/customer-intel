import hashlib
import hmac
from collections.abc import Callable, Generator
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.auth.service import AuthContext, resolve_session
from app.config import Settings, get_settings
from app.db.session import system_session, tenant_session
from app.models import Role
from app.pii.crypto import PiiCipher, decode_key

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


templates.env.globals["static_url"] = static_url  # pyright: ignore[reportArgumentType]  # jinja types globals narrowly


class LoginRequiredError(Exception):
    """Raised for unauthenticated page requests; handled by redirecting to /login."""


class PasswordChangeRequiredError(Exception):
    """Raised when the password was set by someone else; handled by redirecting to change it."""


class TwoFactorRequiredError(Exception):
    """Raised when an admin without 2FA asks for any page; handled by redirecting to setup."""


@lru_cache
def get_cipher() -> PiiCipher:
    settings = get_settings()
    return PiiCipher(
        decode_key(settings.pii_encryption_key.get_secret_value()),
        decode_key(settings.pii_index_key.get_secret_value()),
    )


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def get_session_auth(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> AuthContext:
    """A signed-in user, without the 2FA enrollment rule. Only for the enrollment pages."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise LoginRequiredError
    with system_session() as db:
        ctx = resolve_session(db, settings, token)
    if ctx is None:
        raise LoginRequiredError
    return ctx


SessionAuth = Annotated[AuthContext, Depends(get_session_auth)]


def get_auth(ctx: SessionAuth, settings: Annotated[Settings, Depends(get_settings)]) -> AuthContext:
    if ctx.must_change_password:
        raise PasswordChangeRequiredError
    if settings.require_admin_2fa and ctx.role == "admin" and not ctx.mfa_enrolled:
        raise TwoFactorRequiredError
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


Csrf = Depends(verify_csrf)
SessionCsrf = Depends(verify_session_csrf)


def render(request: Request, name: str, ctx: AuthContext | None, **context: Any) -> Any:
    return templates.TemplateResponse(request, name, {"auth": ctx, **context})
