import uuid
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select

from app.auth.service import AuthContext
from app.models import Customer, ImportBatch, SocialAccount
from app.research.queue import (
    BatchControlError,
    refresh_social,
    set_research_status,
    start_research,
)
from app.research.review import ReviewError, resolve_website_review
from app.social.review import ProfileReviewError, add_profile, decide_profile
from app.web.deps import Csrf, Db, client_ip, render, require_role

router = APIRouter()
Lead = Annotated[AuthContext, Depends(require_role("admin", "lead"))]


def _batch_or_404(db: Db, batch_id: uuid.UUID) -> ImportBatch:
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404)
    return batch


def _parse_cap(value: str) -> Decimal | None:
    value = value.strip()
    if not value:
        return None
    try:
        cap = Decimal(value)
    except InvalidOperation as exc:
        raise BatchControlError("Budget cap must be a number of rupees") from exc
    if cap <= 0:
        raise BatchControlError("Budget cap must be positive")
    return cap


@router.post("/batches/{batch_id}/research", dependencies=[Csrf])
def research_control(
    request: Request,
    db: Db,
    ctx: Lead,
    batch_id: uuid.UUID,
    action: Annotated[Literal["start", "pause", "resume", "cancel"], Form()],
    budget_cap_inr: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    batch = _batch_or_404(db, batch_id)
    try:
        if action == "start":
            start_research(
                db,
                batch=batch,
                budget_cap_inr=_parse_cap(budget_cap_inr),
                user_id=ctx.user_id,
                ip=client_ip(request),
            )
        else:
            set_research_status(
                db, batch=batch, action=action, user_id=ctx.user_id, ip=client_ip(request)
            )
    except BatchControlError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return RedirectResponse(f"/batches/{batch.id}", status_code=303)


def _review_counts(db: Db) -> dict[str, int]:
    websites = db.scalar(
        select(func.count())
        .select_from(Customer)
        .where(Customer.website_status.in_(("review", "missing")), Customer.status != "merged")
    )
    profiles = db.scalar(
        select(func.count()).select_from(SocialAccount).where(SocialAccount.status == "review")
    )
    return {"websites": websites or 0, "profiles": profiles or 0}


@router.get("/review/websites")
def website_review_page(request: Request, db: Db, ctx: Lead, error: str | None = None) -> Response:
    customers = db.scalars(
        select(Customer)
        .where(Customer.website_status.in_(("review", "missing")), Customer.status != "merged")
        .order_by(Customer.website_confidence.desc().nulls_last(), Customer.company_name)
        .limit(200)
    ).all()
    return render(
        request,
        "review_websites.html",
        ctx,
        customers=customers,
        error=error,
        counts=_review_counts(db),
    )


def _profiles_page(request: Request, db: Db, ctx: AuthContext, error: str | None) -> Response:
    rows = db.execute(
        select(SocialAccount, Customer)
        .join(Customer, Customer.id == SocialAccount.customer_id)
        .where(SocialAccount.status == "review", Customer.status != "merged")
        .order_by(Customer.company_name, SocialAccount.platform, SocialAccount.match_score.desc())
        .limit(300)
    ).all()
    response = render(
        request,
        "review_profiles.html",
        ctx,
        rows=rows,
        error=error,
        counts=_review_counts(db),
    )
    if error:
        response.status_code = 400
    return response


@router.get("/review/profiles")
def profile_review_page(request: Request, db: Db, ctx: Lead) -> Response:
    return _profiles_page(request, db, ctx, None)


@router.post("/review/profiles/{account_id}", dependencies=[Csrf])
def profile_review_action(
    request: Request,
    db: Db,
    ctx: Lead,
    account_id: uuid.UUID,
    action: Annotated[Literal["accept", "reject"], Form()],
) -> Response:
    account = db.get(SocialAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404)
    try:
        decide_profile(
            db, account=account, action=action, user_id=ctx.user_id, ip=client_ip(request)
        )
    except ProfileReviewError as exc:
        db.rollback()
        return _profiles_page(request, db, ctx, str(exc))
    db.commit()
    return RedirectResponse("/review/profiles", status_code=303)


@router.post("/customers/{customer_id}/refresh-social", dependencies=[Csrf])
def refresh_social_action(request: Request, db: Db, ctx: Lead, customer_id: uuid.UUID) -> Response:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    if not refresh_social(db, customer=customer, user_id=ctx.user_id, ip=client_ip(request)):
        raise HTTPException(status_code=409, detail="Research this customer before refreshing")
    db.commit()
    return RedirectResponse(f"/batches/{customer.batch_id}#customers", status_code=303)


@router.post("/customers/{customer_id}/profiles", dependencies=[Csrf])
def add_profile_action(
    request: Request,
    db: Db,
    ctx: Lead,
    customer_id: uuid.UUID,
    url: Annotated[str, Form(max_length=500)],
) -> Response:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    try:
        add_profile(db, customer=customer, url=url, user_id=ctx.user_id, ip=client_ip(request))
    except ProfileReviewError as exc:
        db.rollback()
        return _profiles_page(request, db, ctx, str(exc))
    db.commit()
    return RedirectResponse(f"/batches/{customer.batch_id}#customers", status_code=303)


@router.post("/review/websites/{customer_id}", dependencies=[Csrf])
def website_review_action(
    request: Request,
    db: Db,
    ctx: Lead,
    customer_id: uuid.UUID,
    action: Annotated[Literal["confirm", "reject", "set_url"], Form()],
    url: Annotated[str, Form(max_length=2048)] = "",
) -> Response:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    try:
        resolve_website_review(
            db,
            customer=customer,
            action=action,
            url=url or None,
            user_id=ctx.user_id,
            ip=client_ip(request),
        )
    except ReviewError as exc:
        db.rollback()
        customers = db.scalars(
            select(Customer).where(Customer.website_status.in_(("review", "missing"))).limit(200)
        ).all()
        response = render(request, "review_websites.html", ctx, customers=customers, error=str(exc))
        response.status_code = 400
        return response
    db.commit()
    return RedirectResponse("/review/websites", status_code=303)
