"""Error pages: people get a page in the normal layout with a way back, never raw JSON.

Machine callers (fetch from app.js, .json downloads) still get JSON.
"""

import logging
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth.service import AuthContext, resolve_session
from app.config import get_settings
from app.db.session import system_session
from app.web.deps import SESSION_COOKIE, templates

log = logging.getLogger(__name__)

# Headline and next step per status; the route's own detail (already plain English) is the body.
_COPY: dict[int, tuple[str, str]] = {
    400: ("That didn't work", "Check what you entered and try again."),
    403: ("You don't have access to this", "Ask an admin if you need it."),
    404: ("We couldn't find that", "It may have been erased, or the link is incomplete."),
    409: ("That can't be done right now", "The page has changed since you opened it."),
    429: ("Too many requests", "Wait a few seconds and try again."),
    503: ("Temporarily unavailable", "Try again in a few minutes."),
    500: ("Something went wrong on our side", "Try again. If it keeps happening, tell your admin."),
}
# Details worth rewording for people; others are shown as written.
_DETAIL: dict[str, str] = {
    "Not allowed for your role": "This page is for admins and sales leads.",
    "Form expired; reload the page and retry": "This form expired. Reload the page and try again.",
    "Not Found": "",
}


def wants_json(request: Request) -> bool:
    path = request.url.path
    accept = request.headers.get("accept", "")
    return (
        path.endswith((".json", "/progress"))
        or path.startswith("/healthz")
        or ("application/json" in accept and "text/html" not in accept)
    )


def _viewer(request: Request) -> AuthContext | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        with system_session() as db:
            return resolve_session(db, get_settings(), token)
    except Exception:  # the error page must render even if the database is the problem
        return None


def error_page(request: Request, status: int, detail: Any = None) -> Response:
    if wants_json(request):
        return JSONResponse(
            {"detail": detail or _COPY.get(status, _COPY[500])[0]}, status_code=status
        )
    title, hint = _COPY.get(status, _COPY[500] if status >= 500 else _COPY[400])
    message = _DETAIL.get(str(detail), str(detail)) if detail else ""
    auth = _viewer(request)
    response = templates.TemplateResponse(
        request,
        "error.html",
        {"auth": auth, "status": status, "title": title, "message": message, "hint": hint},
        status_code=status,
    )
    return response


async def http_error(request: Request, exc: Exception) -> Response:
    if not isinstance(exc, StarletteHTTPException):  # registered for that type only
        return await server_error(request, exc)
    response = error_page(request, exc.status_code, exc.detail)
    for name, value in (exc.headers or {}).items():
        response.headers[name] = value
    return response


async def server_error(request: Request, exc: Exception) -> Response:
    log.exception("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return error_page(request, 500)
