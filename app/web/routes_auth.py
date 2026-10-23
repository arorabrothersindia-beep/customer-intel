from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from app.auth.service import RateLimitedError, sign_in, sign_out
from app.db.session import system_session
from app.web.deps import SESSION_COOKIE, AppSettings, client_ip, render

router = APIRouter()


@router.get("/login")
def login_page(request: Request) -> Response:
    return render(request, "login.html", None, error=None)


@router.post("/login")
def login(
    request: Request,
    settings: AppSettings,
    email: Annotated[str, Form(max_length=320)],
    password: Annotated[str, Form(max_length=1024)],
) -> Response:
    try:
        with system_session() as db:
            result = sign_in(db, settings, email=email, password=password, ip=client_ip(request))
    except RateLimitedError:
        response = render(
            request,
            "login.html",
            None,
            error=(
                f"Too many failed sign-ins. Wait {settings.login_window_minutes} minutes "
                "and try again."
            ),
        )
        response.status_code = 429
        return response
    if result is None:
        response = render(request, "login.html", None, error="Email or password is wrong.")
        response.status_code = 401
        return response
    token, _ = result
    response = RedirectResponse("/batches", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_absolute_hours * 3600,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )
    return response


@router.post("/logout")
def logout(request: Request) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with system_session() as db:
            sign_out(db, token)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response
