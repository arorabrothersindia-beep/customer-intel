import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.admin import deletion
from app.auth.service import AuthContext
from app.models import Customer
from app.reports.exports import BATCH_COLUMNS, batch_rows, to_xlsx
from app.research.queue import queue_customers, regenerate_report
from app.web import customer_table
from app.web.deps import Auth, Csrf, Db, client_ip, download_name, render, require_role

router = APIRouter()
Lead = Annotated[AuthContext, Depends(require_role("admin", "lead"))]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_SELECTED = 500


@router.get("/customers")
def customers_page(
    request: Request,
    db: Db,
    ctx: Auth,
    q: Annotated[str, Query(max_length=200)] = "",
    show: str = "all",
    sort: str = "name",
    page: Annotated[int, Query(ge=1)] = 1,
    issue: Annotated[str, Query(max_length=40)] = "",
) -> Response:
    cp = customer_table.load_page(
        db, scope=[Customer.status != "merged"], base_url="/customers", anchor="",
        q=q, show=show, sort=sort, page=page, issue=issue,
    )  # fmt: skip
    return render(request, "customers.html", ctx, cp=cp, can_edit=ctx.role in ("admin", "lead"))


def _safe_next(value: str) -> str:
    """Only same-site relative paths, so a form can't bounce the user elsewhere."""
    if value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/customers"


def _with_done(path: str, code: str, n: int | None = None) -> str:
    base, _, anchor = path.partition("#")
    sep = "&" if "?" in base else "?"
    extra = f"&n={n}" if n is not None else ""
    return f"{base}{sep}done={code}{extra}" + (f"#{anchor}" if anchor else "")


@router.post("/customers/bulk", dependencies=[Csrf])
def bulk_action(
    request: Request,
    db: Db,
    ctx: Lead,
    action: Annotated[Literal["research", "rewrite", "export", "erase"], Form()],
    customer_ids: Annotated[list[uuid.UUID], Form()] = [],  # noqa: B006  (FastAPI form default)
    next: Annotated[str, Form(max_length=2000)] = "/customers",
) -> Response:
    back = _safe_next(next)
    if not customer_ids:
        return RedirectResponse(_with_done(back, "nothing_selected"), status_code=303)
    if len(customer_ids) > MAX_SELECTED:
        raise HTTPException(
            status_code=400, detail=f"Select at most {MAX_SELECTED} customers at once"
        )
    customers = db.scalars(select(Customer).where(Customer.id.in_(customer_ids))).all()
    ip = client_ip(request)
    if action == "export":
        rows = batch_rows(db, None, str(request.base_url).rstrip("/"), [c.id for c in customers])
        db.commit()
        content = to_xlsx(BATCH_COLUMNS, rows, "Customers")
        name = download_name("selected-customers", "results", "xlsx")
        return Response(
            content, media_type=XLSX,
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )  # fmt: skip
    if action == "research":
        n = queue_customers(db, customers=customers, user_id=ctx.user_id, ip=ip)
        db.commit()
        return RedirectResponse(_with_done(back, "queued", n), status_code=303)
    if action == "rewrite":
        n = sum(regenerate_report(db, customer=c, user_id=ctx.user_id, ip=ip) for c in customers)
        db.commit()
        return RedirectResponse(_with_done(back, "rewrites_started", n), status_code=303)
    if ctx.role != "admin":
        raise HTTPException(status_code=403, detail="Not allowed for your role")
    n = 0
    for c in customers:
        try:
            deletion.request_deletion(
                db, customer=c, reason="Requested from a customer list", suppress=False,
                user_id=ctx.user_id, ip=ip,
            )  # fmt: skip
            n += 1
        except deletion.DeletionError:
            continue  # already requested; the Privacy page lists it
    db.commit()
    return RedirectResponse(_with_done("/admin/privacy", "erasures_requested", n), status_code=303)
