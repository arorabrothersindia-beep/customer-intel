import hmac
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response

from app.auth import mfa, totp
from app.auth.passwords import WeakPasswordError
from app.auth.service import (
    RateLimitedError,
    WrongPasswordError,
    change_password,
    complete_second_factor,
    resolve_pending,
    resolve_session,
    sign_in,
    sign_out,
)
from app.config import Settings
from app.db.session import system_session, tenant_session
from app.models import User
from app.web.deps import (
    SESSION_COOKIE,
    AppSettings,
    Cipher,
    LoginRequiredError,
    SessionAuth,
    SessionCsrf,
    client_ip,
    home_for,
    render,
    safe_next,
    with_done,
)

router = APIRouter()


def _with_session_cookie(response: Response, settings: Settings, token: str) -> Response:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_absolute_hours * 3600,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )
    return response


def _rate_limited(request: Request, settings: Settings, template: str) -> Response:
    response = render(
        request,
        template,
        None,
        error=(
            f"Too many failed sign-ins. Wait {settings.login_window_minutes} minutes and try again."
        ),
    )
    response.status_code = 429
    return response


def _next(value: str) -> str:
    """A same-site page to return to after sign-in, or "" (then the role's home)."""
    return safe_next(value, "") if value and not value.startswith(("/login", "/logout")) else ""


@router.get("/login")
def login_page(request: Request, next: Annotated[str, Query(max_length=2000)] = "") -> Response:
    return render(request, "login.html", None, error=None, next=_next(next))


@router.post("/login")
def login(
    request: Request,
    settings: AppSettings,
    email: Annotated[str, Form(max_length=320)],
    password: Annotated[str, Form(max_length=1024)],
    next: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    back = _next(next)
    try:
        with system_session() as db:
            result = sign_in(db, settings, email=email, password=password, ip=client_ip(request))
    except RateLimitedError:
        return _rate_limited(request, settings, "login.html")
    if result is None:
        response = render(
            request, "login.html", None, error="Email or password is wrong.", next=back
        )
        response.status_code = 401
        return response
    token, ctx = result
    if ctx.mfa_pending:
        target = "/login/2fa" + (f"?{urlencode({'next': back})}" if back else "")
    else:
        target = back or home_for(ctx.role)
    return _with_session_cookie(RedirectResponse(target, status_code=303), settings, token)


@router.get("/login/2fa")
def second_factor_page(
    request: Request, next: Annotated[str, Query(max_length=2000)] = ""
) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    with system_session() as db:
        user = resolve_pending(db, token) if token else None
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return render(request, "login_2fa.html", None, error=None, next=_next(next))


@router.post("/login/2fa")
def second_factor(
    request: Request,
    settings: AppSettings,
    cipher: Cipher,
    code: Annotated[str, Form(max_length=64)],
    next: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    back = _next(next)
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return RedirectResponse("/login", status_code=303)
    try:
        with system_session() as db:
            result = complete_second_factor(
                db, settings, cipher, token=token, code=code, ip=client_ip(request)
            )
            still_pending = result is None and resolve_pending(db, token) is not None
    except RateLimitedError:
        return _rate_limited(request, settings, "login_2fa.html")
    if result is None:
        if not still_pending:
            return RedirectResponse("/login", status_code=303)
        response = render(
            request, "login_2fa.html", None, error="That code did not work.", next=back
        )
        response.status_code = 401
        return response
    new_token, ctx = result
    target = back or home_for(ctx.role)
    return _with_session_cookie(RedirectResponse(target, status_code=303), settings, new_token)


def _enrollment_page(
    request: Request,
    ctx: SessionAuth,
    settings: Settings,
    user: User,
    secret: str | None,
    *,
    error: str | None = None,
    recovery_codes: list[str] | None = None,
) -> Response:
    uri = totp.otpauth_uri(secret, user.email, settings.mfa_issuer) if secret else None
    return render(
        request,
        "account_2fa.html",
        ctx,
        user=user,
        secret=secret,
        qr=mfa.qr_data_uri(uri) if uri else None,
        error=error,
        recovery_codes=recovery_codes,
        required=settings.require_admin_2fa and ctx.role == "admin",
    )


@router.get("/account/2fa")
def enrollment_page(
    request: Request, ctx: SessionAuth, settings: AppSettings, cipher: Cipher
) -> Response:
    with tenant_session(ctx.tenant_id) as db:
        user = db.get(User, ctx.user_id)
        if user is None:
            raise LoginRequiredError
        secret = None
        if user.totp_enabled_at is None:
            secret = mfa.pending_secret(cipher, user) or mfa.start_enrollment(db, cipher, user)
            db.commit()
        return _enrollment_page(request, ctx, settings, user, secret)


@router.post("/account/2fa", dependencies=[SessionCsrf])
def confirm_enrollment(
    request: Request,
    ctx: SessionAuth,
    settings: AppSettings,
    cipher: Cipher,
    code: Annotated[str, Form(max_length=64)],
) -> Response:
    with tenant_session(ctx.tenant_id) as db:
        user = db.get(User, ctx.user_id)
        if user is None:
            raise LoginRequiredError
        if user.totp_enabled_at is not None:
            return RedirectResponse("/account/2fa", status_code=303)
        codes = mfa.confirm_enrollment(db, cipher, user, code, ip=client_ip(request))
        if codes is None:
            secret = mfa.pending_secret(cipher, user) or mfa.start_enrollment(db, cipher, user)
            db.commit()
            response = _enrollment_page(
                request,
                ctx,
                settings,
                user,
                secret,
                error="That code did not work. Try the next one.",
            )
            response.status_code = 400
            return response
        db.commit()
        return _enrollment_page(request, ctx, settings, user, None, recovery_codes=codes)


@router.get("/account/password")
def password_page(request: Request, ctx: SessionAuth) -> Response:
    return render(
        request, "account_password.html", ctx, error=None, required=ctx.must_change_password
    )


@router.post("/account/password", dependencies=[SessionCsrf])
def change_password_submit(
    request: Request,
    ctx: SessionAuth,
    current: Annotated[str, Form(max_length=1024)],
    new: Annotated[str, Form(max_length=1024)],
    confirm: Annotated[str, Form(max_length=1024)],
) -> Response:
    def again(error: str) -> Response:
        response = render(
            request, "account_password.html", ctx, error=error, required=ctx.must_change_password
        )
        response.status_code = 400
        return response

    if new != confirm:
        return again("The new passwords don't match.")
    with tenant_session(ctx.tenant_id) as db:
        user = db.get(User, ctx.user_id)
        if user is None:
            raise LoginRequiredError
        try:
            change_password(
                db,
                user=user,
                current=current,
                new=new,
                keep_token=request.cookies.get(SESSION_COOKIE),
                ip=client_ip(request),
            )
        except (WrongPasswordError, WeakPasswordError) as exc:
            db.commit()  # keeps the audit entry for a wrong current password
            return again(str(exc))
        db.commit()
    return RedirectResponse(with_done(home_for(ctx.role), "password_changed"), status_code=303)


@router.post("/logout")
async def logout(request: Request, settings: AppSettings) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with system_session() as db:
            ctx = resolve_session(db, settings, token)
        if ctx is not None:
            # A signed-in session ends only from its own pages, so no other site can sign you out.
            sent = (await request.form()).get("csrf_token")
            if not isinstance(sent, str) or not hmac.compare_digest(sent, ctx.csrf_token):
                raise HTTPException(
                    status_code=403, detail="Form expired; reload the page and retry"
                )
        with system_session() as db:
            sign_out(db, token)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response
