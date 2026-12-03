import datetime as dt
import uuid
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import exists, func, or_, select

from app import audit
from app.admin import deletion
from app.auth.service import AuthContext
from app.intake.repair import repair_customer
from app.models import Customer, DataQualityIssue, Report, SavedView
from app.ops.health import ai_down
from app.reports.exports import BATCH_COLUMNS, batch_rows, to_xlsx
from app.research.queue import queue_customers, regenerate_report
from app.web import company as company_page
from app.web import (
    customer_table,
    features,
    notifications,
    onboarding,
    saved_views,
    team_reports,
)
from app.web.deps import (
    Auth,
    Cipher,
    Csrf,
    Db,
    client_ip,
    download_name,
    home_for,
    place,
    render,
    require_role,
    safe_next,
    with_done,
)

router = APIRouter()
Admin = Annotated[AuthContext, Depends(require_role("admin"))]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_SELECTED = 500


@router.get("/")
def home(ctx: Auth) -> Response:
    return RedirectResponse(home_for(ctx.role), status_code=303)


@router.get("/dashboard")
def dashboard_page(
    request: Request, db: Db, ctx: Auth, company: uuid.UUID | None = None
) -> Response:
    """Every role's start (D117, D123, D127): the search and, once a company was searched
    for, its details. Sales admins also see their getting-started steps."""
    if company is None:
        return render_dashboard(request, db, ctx)
    customer = company_page.find_customer(db, company)
    if customer is None:
        gone = "That company is no longer on file. Search again."
        return render_dashboard(request, db, ctx, error=gone, status=404)
    return render_dashboard(request, db, ctx, customer=customer)


def render_dashboard(
    request: Request,
    db: Db,
    ctx: AuthContext,
    *,
    error: str | None = None,
    q: str = "",
    status: int = 200,
    customer: Customer | None = None,
    company_error: str | None = None,
) -> Response:
    """The dashboard, with what went wrong when its search could not be answered (D121)."""
    response = render(
        request, "dashboard.html", ctx,
        ai_down=ai_down(db, ctx.tenant_id),  # the search can't read images then (D123)
        gs=onboarding.for_user(db, ctx, request.cookies),
        now=dt.datetime.now(dt.UTC),  # the band's date line, shown in India time
        error=error, q=q,
        company=company_page.load(db, customer, error=company_error) if customer else None,
    )  # fmt: skip
    response.status_code = status
    return response


@router.get("/notifications")
def notifications_panel(request: Request, db: Db, ctx: Auth) -> Response:
    """The bell's panel (D79), loaded when it opens: tasks and alerts, with Keep or Not theirs
    for websites right there. A fragment."""
    centre = notifications.load(db, ctx, request.cookies)
    return render(request, "_notifications.html", ctx, centre=centre)


@router.get("/reports")
def reports_page(request: Request, db: Db, ctx: Admin, days: int = 30) -> Response:
    """Three ready-made team reports (D81), each a table and an Excel download."""
    days = days if days in team_reports.PERIODS else 30
    return render(
        request, "reports.html", ctx, reports=team_reports.build(db, days), days=days,
        periods=team_reports.PERIODS,
    )  # fmt: skip


@router.get("/reports/{key}.xlsx")
def report_download(request: Request, db: Db, ctx: Admin, key: str, days: int = 30) -> Response:
    make = team_reports.BUILDERS.get(key)
    if make is None:
        raise HTTPException(status_code=404)
    days = days if days in team_reports.PERIODS else 30
    report = make(db, dt.datetime.now(dt.UTC) - dt.timedelta(days=days))
    name = download_name(report.title.lower().replace(" ", "-"), f"last-{days}-days", "xlsx")
    return Response(
        to_xlsx(report.header, report.sheet, report.title), media_type=XLSX,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )  # fmt: skip


@router.get("/features")
def features_page(request: Request, db: Db, ctx: Auth) -> Response:
    """What the tool does, with this workspace's own numbers (D76). Every role sees it."""
    return render(
        request, "features.html", ctx, f=features.load_features(db), strong_fit=features.STRONG_FIT
    )


@router.get("/lookup")
def lookup(
    db: Db, ctx: Auth, q: Annotated[str, Query(min_length=1, max_length=100)]
) -> JSONResponse:
    """Matches for the command palette (Ctrl+K, D72): customers by name. Only company-level
    fields are returned, never a contact person, phone or email."""
    words = q.strip().replace("%", "").replace("_", "")
    if not words:
        return JSONResponse({"results": []}, headers={"Cache-Control": "no-store"})
    term = f"%{words}%"
    has_report = exists().where(Report.customer_id == Customer.id)
    found = db.execute(
        select(Customer, has_report)
        .where(
            Customer.status != "merged",
            or_(Customer.company_name.ilike(term), Customer.trading_name.ilike(term)),
        )
        .order_by(Customer.priority_score.desc().nulls_last(), func.lower(Customer.company_name))
        .limit(8)
    ).all()
    results = [
        {
            "label": c.trading_name or c.company_name or "(no company name)",
            "detail": place(c) or "Customer",
            "href": f"/customers/{c.id}/report" if ready else f"/customers?q={quote(q)}",
        }
        for c, ready in found
    ]
    return JSONResponse({"results": results}, headers={"Cache-Control": "no-store"})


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
    trade: Annotated[list[str] | None, Query(max_length=40)] = None,
) -> Response:
    trade = trade or []
    cp = customer_table.load_page(
        db, scope=[Customer.status != "merged"], base_url="/customers", anchor="",
        q=q, show=show, sort=sort, page=page, issue=issue, trade=trade,
    )  # fmt: skip
    return render(
        request, "customers.html", ctx, cp=cp, can_edit=ctx.role == "admin",
        views=saved_views.mine(db, ctx.user_id, "/customers"),
    )  # fmt: skip


@router.get("/customers/export.xlsx")
def export_filtered(
    request: Request,
    db: Db,
    ctx: Admin,
    q: Annotated[str, Query(max_length=200)] = "",
    show: str = "all",
    issue: Annotated[str, Query(max_length=40)] = "",
    trade: Annotated[list[str] | None, Query(max_length=40)] = None,
) -> Response:
    """Every customer the table's filters match, not only the page on screen (D80)."""
    ids = customer_table.matching_ids(
        db, scope=[Customer.status != "merged"], q=q, show=show, issue=issue, trade=trade or []
    )
    rows = batch_rows(db, None, str(request.base_url).rstrip("/"), ids)
    audit.record(
        db,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        action="export.customers_filtered",
        ip=client_ip(request),
        details={"rows": len(rows)},
    )  # fmt: skip  (audit L4)
    db.commit()
    content = to_xlsx(BATCH_COLUMNS, rows, "Customers")
    name = download_name("filtered-customers", "results", "xlsx")
    return Response(
        content, media_type=XLSX,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )  # fmt: skip


@router.post("/views", dependencies=[Csrf])
def save_view(
    request: Request,
    db: Db,
    ctx: Auth,
    name: Annotated[str, Form(max_length=60)],
    path: Annotated[str, Form(max_length=200)],
    query: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    """Save the table's current filters under a name (D80). Private to this person."""
    if not saved_views.valid_path(path) or not name.strip():
        raise HTTPException(status_code=400, detail="That view can't be saved")
    cleaned = saved_views.clean_query(query)
    back = path + (f"?{cleaned}" if cleaned else "")
    if saved_views.count(db, ctx.user_id) >= saved_views.MAX_VIEWS:
        return RedirectResponse(with_done(back, "views_full"), status_code=303)
    db.add(SavedView(tenant_id=ctx.tenant_id, user_id=ctx.user_id, name=name.strip()[:60],
                     path=path, query=cleaned, pinned=False))  # fmt: skip
    db.commit()
    return RedirectResponse(with_done(back, "view_saved"), status_code=303)


def _my_view(db: Db, ctx: AuthContext, view_id: uuid.UUID) -> SavedView:
    view = db.get(SavedView, view_id)
    if view is None or view.user_id != ctx.user_id:
        raise HTTPException(status_code=404)
    return view


@router.post("/views/{view_id}/pin", dependencies=[Csrf])
def pin_view(request: Request, db: Db, ctx: Auth, view_id: uuid.UUID) -> Response:
    view = _my_view(db, ctx, view_id)
    view.pinned = not view.pinned
    done = "view_pinned" if view.pinned else "view_unpinned"
    back = saved_views.href(view)
    db.commit()
    return RedirectResponse(with_done(back, done), status_code=303)


@router.post("/views/{view_id}/delete", dependencies=[Csrf])
def delete_view(request: Request, db: Db, ctx: Auth, view_id: uuid.UUID) -> Response:
    view = _my_view(db, ctx, view_id)
    back = view.path if saved_views.valid_path(view.path) else "/customers"
    db.delete(view)
    db.commit()
    return RedirectResponse(with_done(back, "view_deleted"), status_code=303)


@router.post("/customers/bulk", dependencies=[Csrf])
def bulk_action(
    request: Request,
    db: Db,
    ctx: Admin,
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
        audit.record(
            db,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            action="export.customers_selected",
            ip=ip,
            details={"rows": len(rows)},
        )  # fmt: skip  (audit L4)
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


@router.post("/customers/{customer_id}/delete", dependencies=[Csrf])
def delete_customer(
    request: Request,
    db: Db,
    ctx: Admin,
    customer_id: uuid.UUID,
    next: Annotated[str, Form(max_length=2000)] = "/customers",
) -> Response:
    """Delete a company that is not needed (D126). Sales admins only; the page asks first."""
    customer = _customer_or_404(db, customer_id)
    back = safe_next(next, "/customers")
    try:
        deletion.delete_company(
            db, customer=customer, user_id=ctx.user_id, ip=client_ip(request)
        )  # fmt: skip
    except deletion.DeletionError as exc:
        db.rollback()
        return RedirectResponse(with_done(back, f"delete_{exc}"), status_code=303)
    db.commit()
    if str(customer_id) in back:  # its own page is gone
        back = "/dashboard" if back.startswith("/dashboard") else "/customers"
    return RedirectResponse(with_done(back, "company_deleted"), status_code=303)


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
    # ERP dates are not edited on this page, so an issue about them cannot be fixed here.
    issues = [i for i in issues if i.field not in ("created_on", "last_sale")]
    response = render(
        request, "customer_edit.html", ctx, customer=customer, issues=issues, back=back,
        error=error,
    )  # fmt: skip
    if error:
        response.status_code = 400
    return response


def _back_to_row(customer: Customer, next_url: str) -> str:
    return safe_next(next_url, "/customers") if next_url else f"/customers#row-{customer.id}"


@router.get("/customers/{customer_id}/edit")
def edit_customer_page(
    request: Request,
    db: Db,
    ctx: Admin,
    customer_id: uuid.UUID,
    next: str = "",
) -> Response:
    customer = _customer_or_404(db, customer_id)
    return _edit_page(request, db, ctx, customer, _back_to_row(customer, next), None)


@router.post("/customers/{customer_id}/edit", dependencies=[Csrf])
def edit_customer(
    request: Request,
    db: Db,
    ctx: Admin,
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
