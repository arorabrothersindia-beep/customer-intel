"""Admin privacy and settings console (FR-24, FR-21, F14 switches) and rep feedback (FR-19)."""

import datetime as dt
import uuid
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import func, select

from app import audit
from app.admin import access, deletion, suppression
from app.admin import settings as tenant_settings
from app.auth.service import AuthContext
from app.config import get_settings
from app.llm.router import month_start
from app.models import (
    Claim,
    Customer,
    DeletionRequest,
    Feedback,
    ImportBatch,
    LLMCall,
    ProviderCall,
    SocialAccount,
    SuppressionEntry,
    Tenant,
)
from app.ops import costs
from app.reports.assessment import CUSTOMER_TYPES
from app.research.budget import month_spent
from app.web import customer_table
from app.web.deps import (
    AppSettings,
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
Admin = Annotated[AuthContext, Depends(require_role("admin"))]


def _customer(db: Db, customer_id: uuid.UUID) -> Customer:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    return customer


# --- privacy: suppression list and deletion requests -------------------------------------


PRIVACY_SEARCH_LIMIT = 20
# The erasure summary's table names as words, (one, many) (ux-11).
ERASED_WORDS: dict[str, tuple[str, str]] = {
    "claims": ("fact", "facts"),
    "reports": ("briefing", "briefings"),
    "research_runs": ("research run", "research runs"),
    "social_posts": ("social post", "social posts"),
    "social_accounts": ("social profile", "social profiles"),
    "pages": ("web page", "web pages"),
    "customers": ("customer", "customers"),
    "contacts": ("contact record", "contact records"),
    "call_logs": ("call", "calls"),
}


def _privacy_page(
    request: Request,
    db: Db,
    ctx: AuthContext,
    error: str | None,
    note: str | None,
    q: str = "",
    pending: Mapping[str, object] | None = None,
) -> Response:
    entries = db.scalars(
        select(SuppressionEntry).order_by(SuppressionEntry.created_at.desc()).limit(200)
    ).all()
    found: list[tuple[Customer, str]] = []
    if q.strip():
        found = [
            (c, name)
            for c, name in db.execute(
                select(Customer, ImportBatch.file_name)
                .join(ImportBatch, ImportBatch.id == Customer.batch_id)
                .where(customer_table.search_filter(q))
                .order_by(Customer.company_name, Customer.source_row)
                .limit(PRIVACY_SEARCH_LIMIT)
            ).all()
        ]
    requested: set[uuid.UUID | None] = set()
    if found:
        requested = set(
            db.scalars(
                select(DeletionRequest.customer_id).where(
                    DeletionRequest.status == "pending",
                    DeletionRequest.customer_id.in_([c.id for c, _ in found]),
                )
            )
        )
    requests = db.scalars(
        select(DeletionRequest).order_by(DeletionRequest.requested_at.desc()).limit(200)
    ).all()
    response = render(
        request,
        "privacy.html",
        ctx,
        entries=entries,
        entries_total=db.scalar(select(func.count()).select_from(SuppressionEntry)) or 0,
        requests=requests,
        requests_total=db.scalar(select(func.count()).select_from(DeletionRequest)) or 0,
        error=error,
        note=note,
        now=dt.datetime.now(dt.UTC),
        q=q,
        found=found,
        requested=requested,
        pending=pending,
        erased_words=ERASED_WORDS,
    )
    if error:
        response.status_code = 400
    return response


@router.get("/admin/privacy")
def privacy_page(
    request: Request, db: Db, ctx: Admin, q: Annotated[str, Query(max_length=200)] = ""
) -> Response:
    return _privacy_page(request, db, ctx, None, None, q=q)


@router.post("/admin/suppression", dependencies=[Csrf])
def add_suppression(
    request: Request,
    db: Db,
    ctx: Admin,
    cipher: Cipher,
    kind: Annotated[Literal["email", "phone", "domain", "company"], Form()],
    value: Annotated[str, Form(max_length=320)],
    reason: Annotated[str, Form(max_length=200)] = "Opt-out",
    country: Annotated[str, Form(max_length=2)] = "",
    confirm: Annotated[bool, Form()] = False,
) -> Response:
    if not confirm:
        # First step: show what this opt-out would do, then ask to confirm.
        try:
            impact = suppression.preview(
                db, cipher, kind=kind, value=value, country=country.upper() or None
            )
        except suppression.SuppressionError as exc:
            return _privacy_page(request, db, ctx, str(exc), None)
        pending = {"kind": kind, "value": value, "reason": reason, "country": country,
                   "impact": impact}  # fmt: skip
        return _privacy_page(request, db, ctx, None, None, pending=pending)
    try:
        hit = suppression.add_value(
            db,
            cipher,
            tenant_id=ctx.tenant_id,
            kind=kind,
            value=value,
            reason=reason or "Opt-out",
            user_id=ctx.user_id,
            ip=client_ip(request),
            country=country.upper() or None,
        )
    except suppression.SuppressionError as exc:
        db.rollback()
        return _privacy_page(request, db, ctx, str(exc), None)
    db.commit()
    return _privacy_page(request, db, ctx, None, f"Added. {hit} existing customer(s) suppressed.")


@router.post("/admin/suppression/{entry_id}/remove", dependencies=[Csrf])
def remove_suppression(
    request: Request,
    db: Db,
    ctx: Admin,
    cipher: Cipher,
    entry_id: uuid.UUID,
    reason: Annotated[str, Form(max_length=200)] = "",
) -> Response:
    entry = db.get(SuppressionEntry, entry_id)
    if entry is None:
        raise HTTPException(status_code=404)
    try:
        released = suppression.remove(
            db, cipher, entry=entry, reason=reason, user_id=ctx.user_id, ip=client_ip(request)
        )
    except suppression.SuppressionError as exc:
        db.rollback()
        return _privacy_page(request, db, ctx, str(exc), None)
    db.commit()
    who = f"{released} customer{'' if released == 1 else 's'}"
    return _privacy_page(request, db, ctx, None, f"Opt-out removed. {who} can be researched again.")


@router.post("/customers/{customer_id}/deletion-request", dependencies=[Csrf])
def request_deletion(
    request: Request,
    db: Db,
    ctx: Admin,
    customer_id: uuid.UUID,
    reason: Annotated[str, Form(max_length=300)] = "",
    suppress: Annotated[bool, Form()] = False,
) -> Response:
    customer = _customer(db, customer_id)
    try:
        deletion.request_deletion(
            db,
            customer=customer,
            reason=reason,
            suppress=suppress,
            user_id=ctx.user_id,
            ip=client_ip(request),
        )
    except deletion.DeletionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return RedirectResponse("/admin/privacy?done=erasure_requested", status_code=303)


@router.post("/admin/deletions/{request_id}/erase", dependencies=[Csrf])
def erase(
    request: Request,
    db: Db,
    ctx: Admin,
    cipher: Cipher,
    request_id: uuid.UUID,
    confirm: Annotated[bool, Form()] = False,
) -> Response:
    deletion_request = db.get(DeletionRequest, request_id)
    if deletion_request is None:
        raise HTTPException(status_code=404)
    if not confirm:
        return _privacy_page(request, db, ctx, "Tick the box to confirm the erasure.", None)
    try:
        counts = deletion.erase(
            db, cipher, request=deletion_request, user_id=ctx.user_id, ip=client_ip(request)
        )
    except deletion.DeletionError as exc:
        db.rollback()
        return _privacy_page(request, db, ctx, str(exc), None)
    db.commit()
    return _privacy_page(request, db, ctx, None, f"Erased: {sum(counts.values())} records removed.")


@router.get("/customers/{customer_id}/access-export.json")
def access_export(
    request: Request, db: Db, ctx: Admin, cipher: Cipher, customer_id: uuid.UUID
) -> Response:
    customer = _customer(db, customer_id)
    body = access.export(
        db, cipher, customer=customer, viewer_id=ctx.user_id, ip=client_ip(request)
    )
    audit.record(
        db,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        action="export.access",
        target=str(customer.id),
        ip=client_ip(request),
    )
    db.commit()
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "Content-Disposition": "attachment; filename="
            f'"{download_name(customer.company_name, "data-export", "json")}"'
        },
    )


# --- settings console -----------------------------------------------------------------------


HISTORY_PERIODS = (7, 30, 90)


def _settings_page(
    request: Request, db: Db, ctx: AuthContext, error: str | None, saved: bool, days: int = 30
) -> Response:
    tenant = db.get(Tenant, ctx.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404)
    since = month_start()
    by_task = db.execute(
        select(LLMCall.task, func.sum(LLMCall.cost_inr), func.count())
        .where(LLMCall.created_at >= since)
        .group_by(LLMCall.task)
    ).all()
    by_platform = db.execute(
        select(ProviderCall.platform, func.sum(ProviderCall.cost_inr), func.count())
        .where(ProviderCall.created_at >= since)
        .group_by(ProviderCall.platform)
    ).all()
    days = days if days in HISTORY_PERIODS else 30
    history = costs.by_day(db, dt.datetime.now(dt.UTC) - dt.timedelta(days=days))
    response = render(
        request,
        "settings.html",
        ctx,
        tenant=tenant,
        s=tenant_settings.load(tenant),
        customer_types=CUSTOMER_TYPES,
        order_currencies=tenant_settings.ORDER_CURRENCIES,
        spent=month_spent(db, tenant.id),
        by_task=by_task,
        by_platform=by_platform,
        history=history,
        days=days,
        periods=HISTORY_PERIODS,
        platform_adapters=tenant_settings.PLATFORM_ADAPTERS,
        adapter_labels=tenant_settings.ADAPTER_LABELS,
        error=error,
        saved=saved,
        default_cap=get_settings().per_customer_cap_inr,
    )
    if error:
        response.status_code = 400
    return response


@router.get("/admin/settings")
def settings_page(
    request: Request, db: Db, ctx: Admin, saved: bool = False, days: int = 30
) -> Response:
    return _settings_page(request, db, ctx, None, saved, days)


@router.post("/admin/settings", dependencies=[Csrf])
async def save_settings(
    request: Request, db: Db, ctx: Admin, app_settings: AppSettings
) -> Response:
    form = await request.form()

    def work() -> Response:  # database work: off the event loop (sec-2)
        tenant = db.get(Tenant, ctx.tenant_id)
        if tenant is None:
            raise HTTPException(status_code=404)

        def text(name: str) -> str:
            value = form.get(name)
            return value.strip() if isinstance(value, str) else ""

        try:
            budget = Decimal(text("monthly_budget_inr") or "0")
            cap_text = text("per_customer_cap_inr")
            new = tenant_settings.TenantSettings(
                retention=tenant_settings.Retention(
                    report_days=int(text("report_days") or 365),
                    post_days=int(text("post_days") or 90),
                    page_text_days=int(text("page_text_days") or 30),
                ),
                per_customer_cap_inr=Decimal(cap_text) if cap_text else None,
                llm_enabled=form.get("llm_enabled") == "on",
                batch_ai=form.get("batch_ai") == "on",
                order_values={
                    kind: tenant_settings.OrderValue(
                        first_order=Decimal(text(f"first_order_{kind}").replace(",", ""))
                        if text(f"first_order_{kind}")
                        else None,
                        yearly=Decimal(text(f"yearly_{kind}").replace(",", ""))
                        if text(f"yearly_{kind}")
                        else None,
                    )
                    for kind in CUSTOMER_TYPES
                    if text(f"first_order_{kind}") or text(f"yearly_{kind}")
                },
                order_currency=text("order_currency")
                if text("order_currency") in tenant_settings.ORDER_CURRENCIES
                else "USD",
                disabled_sources={
                    p: [a for a in adapters if form.get(f"src_{p}_{a}") != "on"]
                    for p, adapters in tenant_settings.PLATFORM_ADAPTERS.items()
                },
            )
            if budget < 0 or budget > Decimal("10000000"):
                raise ValueError("budget")
        except (InvalidOperation, ValueError, ValidationError):
            return _settings_page(
                request, db, ctx, "Check the numbers: budgets in rupees, retention in days.", False
            )
        old = tenant_settings.load(tenant)
        tenant.monthly_budget_inr = budget
        tenant_settings.store(tenant, new)
        audit.record(
            db,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            action="settings.changed",
            ip=client_ip(request),
            details={
                "monthly_budget_inr": str(budget),
                "before": old.model_dump(mode="json"),
                "after": new.model_dump(mode="json"),
            },
        )
        db.commit()
        return RedirectResponse("/admin/settings?saved=true", status_code=303)

    return await run_in_threadpool(work)


# --- rep feedback ---------------------------------------------------------------------------


@router.post("/feedback", dependencies=[Csrf])
def add_feedback(
    request: Request,
    db: Db,
    ctx: Auth,
    verdict: Annotated[Literal["useful", "wrong", "outdated", "wrong_profile"], Form()],
    claim_id: Annotated[uuid.UUID | None, Form()] = None,
    account_id: Annotated[uuid.UUID | None, Form()] = None,
    note: Annotated[str, Form(max_length=500)] = "",
) -> Response:
    if (claim_id is None) == (account_id is None):
        raise HTTPException(status_code=400, detail="Give feedback on one claim or one profile")
    if claim_id is not None:
        claim = db.get(Claim, claim_id)
        if claim is None or verdict == "wrong_profile":
            raise HTTPException(status_code=404)
        customer_id, subject = claim.customer_id, claim.text
    else:
        account = db.get(SocialAccount, account_id)
        if account is None:
            raise HTTPException(status_code=404)
        customer_id, subject = account.customer_id, account.url
    feedback = Feedback(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        customer_id=customer_id,
        claim_id=claim_id,
        account_id=account_id,
        subject_text=subject[:500],
        verdict=verdict,
        note=note.strip()[:500] or None,
    )
    db.add(feedback)
    db.commit()
    back = f"/customers/{customer_id}/report#" + ("evidence" if claim_id else "profiles-title")
    undo = f"/feedback/{feedback.id}/undo"
    return RedirectResponse(with_done(back, "feedback_added", undo=undo), status_code=303)


@router.post("/feedback/{feedback_id}/undo", dependencies=[Csrf])
def undo_feedback(
    request: Request,
    db: Db,
    ctx: Auth,
    feedback_id: uuid.UUID,
    next: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    """Take back a flag clicked by mistake: whoever left it, or an admin."""
    feedback = db.get(Feedback, feedback_id)
    if feedback is None:
        raise HTTPException(status_code=404)
    if feedback.user_id != ctx.user_id and ctx.role != "admin":
        raise HTTPException(status_code=403)
    customer_id, verdict = feedback.customer_id, feedback.verdict
    db.delete(feedback)
    audit.record(
        db, tenant_id=ctx.tenant_id, user_id=ctx.user_id, action="feedback.removed",
        target=str(feedback_id), ip=client_ip(request), details={"verdict": verdict},
    )  # fmt: skip
    db.commit()
    back = safe_next(next, f"/customers/{customer_id}/report#profiles-title")
    return RedirectResponse(with_done(back, "feedback_removed"), status_code=303)


@router.get("/admin/feedback")
def feedback_page(request: Request, db: Db, ctx: Admin) -> Response:
    rows = db.execute(
        select(Feedback, Customer.company_name)
        .join(Customer, Customer.id == Feedback.customer_id)
        .order_by(Feedback.created_at.desc())
        .limit(300)
    ).all()
    total = db.scalar(select(func.count()).select_from(Feedback)) or 0
    return render(request, "feedback.html", ctx, rows=rows, total=total)
