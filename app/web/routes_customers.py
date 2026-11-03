import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app import calls
from app.admin import deletion
from app.auth.service import AuthContext
from app.intake.repair import repair_customer
from app.models import Customer, DataQualityIssue, ImportBatch
from app.reports.exports import BATCH_COLUMNS, batch_rows, to_xlsx
from app.research.budget import month_spent
from app.research.queue import queue_customers, regenerate_report
from app.web import call_queue, customer_table, dashboard
from app.web.deps import (
    Auth,
    Cipher,
    Csrf,
    Db,
    client_ip,
    download_name,
    render,
    require_role,
    safe_next,
    with_done,
)

router = APIRouter()
Lead = Annotated[AuthContext, Depends(require_role("admin", "lead"))]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_SELECTED = 500


@router.get("/dashboard")
def dashboard_page(request: Request, db: Db, ctx: Lead) -> Response:
    """Home for admins and leads (D68): key figures, charts, what waits, recent activity."""
    return render(request, "dashboard.html", ctx, dash=dashboard.load_dashboard(db, ctx.tenant_id))


@router.get("/queue")
def queue_page(
    request: Request,
    db: Db,
    ctx: Auth,
    list_id: Annotated[uuid.UUID | None, Query(alias="list")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    show_all: Annotated[bool, Query(alias="all")] = False,
) -> Response:
    """Who to call next: follow-ups due first, then customers with a briefing, best fit first.
    Customers called recently wait until they are due again (D70)."""
    staff = ctx.role in ("admin", "lead")
    queue = call_queue.load_queue(
        db, list_id=list_id, page=page, for_staff=staff, show_all=show_all
    )
    spent = month_spent(db, ctx.tenant_id) if staff else None
    return render(
        request, "queue.html", ctx, queue=queue, staff=staff, month_spent=spent,
        outcomes=calls.OUTCOMES, today=calls.today(),
    )  # fmt: skip


@router.get("/customers")
def customers_page(
    request: Request,
    db: Db,
    ctx: Auth,
    q: Annotated[str, Query(max_length=200)] = "",
    show: str = "all",
    sort: str = "priority",
    page: Annotated[int, Query(ge=1)] = 1,
    issue: Annotated[str, Query(max_length=40)] = "",
) -> Response:
    cp = customer_table.load_page(
        db, scope=[Customer.status != "merged"], base_url="/customers", anchor="",
        q=q, show=show, sort=sort, page=page, issue=issue,
    )  # fmt: skip
    return render(request, "customers.html", ctx, cp=cp, can_edit=ctx.role in ("admin", "lead"))


@router.post("/customers/bulk", dependencies=[Csrf])
def bulk_action(
    request: Request,
    db: Db,
    ctx: Lead,
    action: Annotated[Literal["research", "rewrite", "export", "erase"], Form()],
    customer_ids: Annotated[list[uuid.UUID], Form()] = [],  # noqa: B006  (FastAPI form default)
    next: Annotated[str, Form(max_length=2000)] = "/customers",
) -> Response:
    back = safe_next(next, "/customers")
    if not customer_ids:
        return RedirectResponse(with_done(back, "nothing_selected"), status_code=303)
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
        return RedirectResponse(with_done(back, "queued", n), status_code=303)
    if action == "rewrite":
        n = sum(regenerate_report(db, customer=c, user_id=ctx.user_id, ip=ip) for c in customers)
        db.commit()
        return RedirectResponse(with_done(back, "rewrites_started", n), status_code=303)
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
    return RedirectResponse(with_done("/admin/privacy", "erasures_requested", n), status_code=303)


def _customer_or_404(db: Db, customer_id: uuid.UUID) -> Customer:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    return customer


def _edit_page(
    request: Request, db: Db, ctx: AuthContext, customer: Customer, back: str, error: str | None
) -> Response:
    issues = db.scalars(
        select(DataQualityIssue).where(
            DataQualityIssue.customer_id == customer.id, DataQualityIssue.resolved.is_(False)
        )
    ).all()
    response = render(
        request, "customer_edit.html", ctx, customer=customer, issues=issues, back=back,
        batch=db.get(ImportBatch, customer.batch_id), error=error,
    )  # fmt: skip
    if error:
        response.status_code = 400
    return response


def _back_to_row(customer: Customer, next_url: str) -> str:
    return (
        safe_next(next_url, "/customers")
        if next_url
        else f"/batches/{customer.batch_id}#row-{customer.id}"
    )


@router.get("/customers/{customer_id}/edit")
def edit_customer_page(
    request: Request,
    db: Db,
    ctx: Lead,
    customer_id: uuid.UUID,
    next: str = "",
) -> Response:
    customer = _customer_or_404(db, customer_id)
    return _edit_page(request, db, ctx, customer, _back_to_row(customer, next), None)


@router.post("/customers/{customer_id}/edit", dependencies=[Csrf])
def edit_customer(
    request: Request,
    db: Db,
    ctx: Lead,
    cipher: Cipher,
    customer_id: uuid.UUID,
    company_name: Annotated[str, Form(max_length=300)] = "",
    website: Annotated[str, Form(max_length=2048)] = "",
    city: Annotated[str, Form(max_length=120)] = "",
    country: Annotated[str, Form(max_length=60)] = "",
    next: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    customer = _customer_or_404(db, customer_id)
    back = _back_to_row(customer, next)
    if not company_name.strip() and not website.strip():
        return _edit_page(
            request, db, ctx, customer, back, "Give at least a company name or a website."
        )
    values = {"company_name": company_name, "website": website, "city": city, "country": country}
    changed = repair_customer(
        db, cipher, customer=customer, values=values, user_id=ctx.user_id, ip=client_ip(request)
    )
    db.commit()
    done = "customer_saved" if changed else "no_changes"
    return RedirectResponse(with_done(back, done), status_code=303)
