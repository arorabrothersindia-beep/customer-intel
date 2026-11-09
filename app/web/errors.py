"""Error pages: people get a page in the normal layout with a way back, never raw JSON.

Machine callers (fetch from app.js, .json downloads) still get JSON.
"""

import html
import logging
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy.exc import DBAPIError, OperationalError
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
_FALLBACK = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title></head>
<body style="font:17px/1.5 system-ui,sans-serif;color:#1d1d1f;background:#f5f5f7;margin:0">
<main style="max-width:520px;margin:15vh auto;padding:0 20px;text-align:center">
<h1 style="font-size:28px">{title}</h1><p style="color:#6e6e73">{hint}</p>
<p><a href="/batches" style="color:#0066cc">Back to your lists</a></p></main></body></html>"""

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


def error_page(
    request: Request, status: int, detail: Any = None, *, hint: str | None = None,
    look_up_viewer: bool = True,
) -> Response:  # fmt: skip
    if wants_json(request):
        return JSONResponse(
            {"detail": detail or _COPY.get(status, _COPY[500])[0]}, status_code=status
        )
    title, default_hint = _COPY.get(status, _COPY[500] if status >= 500 else _COPY[400])
    hint = hint or default_hint
    message = _DETAIL.get(str(detail), str(detail)) if detail else ""
    auth = _viewer(request) if look_up_viewer else None
    try:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"auth": auth, "status": status, "title": title, "message": message, "hint": hint},
            status_code=status,
        )
    except Exception:  # the layout itself is broken: still answer with a readable page
        log.exception("error page failed to render")
        return HTMLResponse(
            _FALLBACK.format(title=html.escape(title), hint=html.escape(hint)), status
        )


async def http_error(request: Request, exc: Exception) -> Response:
    if not isinstance(exc, StarletteHTTPException):  # registered for that type only
        return await server_error(request, exc)
    response = error_page(request, exc.status_code, exc.detail)
    for name, value in (exc.headers or {}).items():
        response.headers[name] = value
    return response


def database_down(exc: Exception) -> bool:
    """The database could not be reached (stopped, restarting, unreachable): not a bug in a page,
    so people get a plain 503 that says so instead of "something went wrong"."""
    return isinstance(exc, OperationalError) or (
        isinstance(exc, DBAPIError) and exc.connection_invalidated
    )


async def server_error(request: Request, exc: Exception) -> Response:
    if database_down(exc):
        log.error("database unreachable on %s %s: %s", request.method, request.url.path, exc)
        hint = (
            "It usually comes back within a minute. If it doesn't, tell your admin."
            if get_settings().app_env == "prod"
            else "On this computer, run start.bat (or the Culet desktop shortcut) to start it, "
            "then try again."
        )
        # No viewer lookup: it would wait on the same database before drawing the page.
        return error_page(request, 503, "Culet can't reach its database right now.", hint=hint,
                          look_up_viewer=False)  # fmt: skip
    log.exception("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return error_page(request, 500)
