from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from app.config import get_settings
from app.web import (
    routes_admin,
    routes_auth,
    routes_batches,
    routes_privacy,
    routes_reports,
    routes_research,
)
from app.web.deps import LoginRequiredError, TwoFactorRequiredError

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
}


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Customer Intelligence",
        version="0.1.0",
        docs_url="/api/v1/docs",
        openapi_url="/api/v1/openapi.json",
        redoc_url=None,
    )

    @app.exception_handler(LoginRequiredError)
    async def _login_required(  # pyright: ignore[reportUnusedFunction]
        request: Request, exc: LoginRequiredError
    ) -> Response:
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(TwoFactorRequiredError)
    async def _two_factor_required(  # pyright: ignore[reportUnusedFunction]
        request: Request, exc: TwoFactorRequiredError
    ) -> Response:
        return RedirectResponse("/account/2fa", status_code=303)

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
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok", "env": settings.app_env}

    app.include_router(routes_auth.router, include_in_schema=False)
    app.include_router(routes_admin.router, include_in_schema=False)
    app.include_router(routes_batches.router, include_in_schema=False)
    app.include_router(routes_research.router, include_in_schema=False)
    app.include_router(routes_reports.router, include_in_schema=False)
    app.include_router(routes_privacy.router, include_in_schema=False)
    return app


app = create_app()
