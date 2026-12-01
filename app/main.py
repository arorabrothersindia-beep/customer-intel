from collections.abc import Awaitable, Callable
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import get_settings
from app.db.session import limit_waits_for_web, system_session
from app.ops import logs as access_logs
from app.ops.health import live_workers
from app.web import (
    errors,
    routes_admin,
    routes_api,
    routes_assistant,
    routes_auth,
    routes_customers,
    routes_find,
    routes_history,
    routes_ops,
    routes_pipeline,
    routes_privacy,
    routes_reports,
    routes_research,
)
from app.web.deps import (
    STATIC_DIR,
    LoginRequiredError,
    PasswordChangeRequiredError,
    client_ip,
)
from app.web.ratelimit import SlidingWindowLimiter

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; "
        # Luke's best-post embeds (D118): Instagram's and YouTube's own players, nothing else.
        "frame-src https://www.instagram.com https://www.youtube-nocookie.com"
    ),
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Permitted-Cross-Domain-Policies": "none",
    "X-Robots-Tag": "noindex, nofollow",  # an internal tool: never in search results (L10)
}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_UNLIMITED_PATHS = {"/healthz", "/healthz/worker"}


def create_app() -> FastAPI:
    settings = get_settings()
    access_logs.install()  # no query strings (searched emails, phones) in access logs (M1)
    limit_waits_for_web()  # a page never hangs on a row a worker holds (M13)
    # Schema and docs are for development; production does not advertise its routes.
    public_docs = settings.app_env != "prod"
    app = FastAPI(
        title="Culet",
        version="0.1.0",
        docs_url="/api/v1/docs" if public_docs else None,
        openapi_url="/api/v1/openapi.json" if public_docs else None,
        redoc_url=None,
    )
    all_requests = SlidingWindowLimiter(settings.rate_limit_requests_per_minute)
    writes = SlidingWindowLimiter(settings.rate_limit_writes_per_minute)

    app.add_exception_handler(StarletteHTTPException, errors.http_error)
    app.add_exception_handler(Exception, errors.server_error)

    @app.exception_handler(LoginRequiredError)
    async def _login_required(  # pyright: ignore[reportUnusedFunction]
        request: Request, exc: LoginRequiredError
    ) -> Response:
        # Page requests come back after sign-in; form posts don't (they'd need a fresh token).
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        if request.method != "GET" or target == "/":
            return RedirectResponse("/login", status_code=303)
        return RedirectResponse(f"/login?{urlencode({'next': target})}", status_code=303)

    @app.exception_handler(PasswordChangeRequiredError)
    async def _password_change_required(  # pyright: ignore[reportUnusedFunction]
        request: Request, exc: PasswordChangeRequiredError
    ) -> Response:
        return RedirectResponse("/account/password", status_code=303)

    @app.middleware("http")
    async def _rate_limit(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path in _UNLIMITED_PATHS:
            return await call_next(request)
        key = client_ip(request) or "unknown"
        wait = all_requests.hit(key)
        if wait is None and request.method not in _SAFE_METHODS:
            wait = writes.hit(key)
        if wait is not None:
            response = errors.error_page(
                request, 429, "You sent a lot of requests in a short time."
            )
            response.headers["Retry-After"] = str(int(wait) + 1)
            return response
        return await call_next(request)

    @app.middleware("http")
    async def _security_headers(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if settings.secure_cookies:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        if request.url.path.startswith("/static/"):
            # Versioned URLs (static_url), so a long cache is safe.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok", "env": settings.app_env}

    @app.get("/healthz/worker", include_in_schema=False)
    def healthz_worker() -> Response:
        """For an uptime monitor: 503 when no research worker has reported in recently."""
        with system_session() as db:
            workers = len(live_workers(db, settings))
        return JSONResponse(
            {"status": "ok" if workers else "no_worker", "workers": workers},
            status_code=200 if workers else 503,
        )

    app.include_router(routes_auth.router, include_in_schema=False)
    app.include_router(routes_admin.router, include_in_schema=False)
    app.include_router(routes_customers.router, include_in_schema=False)
    app.include_router(routes_find.router, include_in_schema=False)
    app.include_router(routes_research.router, include_in_schema=False)
    app.include_router(routes_reports.router, include_in_schema=False)
    app.include_router(routes_history.router, include_in_schema=False)
    app.include_router(routes_privacy.router, include_in_schema=False)
    app.include_router(routes_ops.router, include_in_schema=False)
    app.include_router(routes_api.router, include_in_schema=False)
    app.include_router(routes_assistant.router, include_in_schema=False)
    app.include_router(routes_pipeline.router, include_in_schema=False)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
