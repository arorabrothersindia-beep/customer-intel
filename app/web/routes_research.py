import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import ColumnElement, func, select

from app.auth.service import AuthContext
from app.models import Customer, ImportBatch, SocialAccount
from app.research.queue import refresh_social, requeue_after_profile
from app.research.review import ReviewError, resolve_website_review
from app.social.review import ProfileReviewError, add_profile, decide_profile
from app.web.customer_table import website_waiting
from app.web.deps import Auth, Csrf, Db, client_ip, render, require_role, safe_next, with_done
from app.web.review_scope import may_review, mine

router = APIRouter()
Admin = Annotated[AuthContext, Depends(require_role("admin"))]


def _review_counts(db: Db, ctx: AuthContext) -> dict[str, int]:
    websites = db.scalar(
        select(func.count())
        .select_from(Customer)
        .where(website_waiting(), Customer.status != "merged", mine(ctx))
    )
    profiles = db.scalar(
        select(func.count())
        .select_from(SocialAccount)
        .join(Customer, Customer.id == SocialAccount.customer_id)
        .where(SocialAccount.status == "review", Customer.status != "merged", mine(ctx))
    )
    return {"websites": websites or 0, "profiles": profiles or 0}


REVIEW_PAGE_SIZE = 50
# Listed on the page: waiting customers, then the optional ones (no site found, but a briefing
# from the record) where pasting a website adds a full briefing.
_WEBSITE_PENDING = (Customer.website_status.in_(("review", "missing")), Customer.status != "merged")


def _queue_lists(
    db: Db, where: tuple[ColumnElement[bool], ...]
) -> list[tuple[uuid.UUID, str, int]]:
    """Lists that have items in a queue, for the list filter: (id, file name, items)."""
    return [
        (batch_id, name, n)
        for batch_id, name, n in db.execute(
            select(ImportBatch.id, ImportBatch.file_name, func.count())
            .join(Customer, Customer.batch_id == ImportBatch.id)
            .where(*where)
            .group_by(ImportBatch.id, ImportBatch.file_name)
            .order_by(ImportBatch.file_name)
        ).all()
    ]


def _paging(total: int, page: int) -> tuple[int, int]:
    pages = max(1, -(-total // REVIEW_PAGE_SIZE))
    return min(max(page, 1), pages), pages


def _websites_page(
    request: Request,
    db: Db,
    ctx: AuthContext,
    error: str | None,
    page: int = 1,
    batch: uuid.UUID | None = None,
) -> Response:
    where = (*_WEBSITE_PENDING, mine(ctx), *((Customer.batch_id == batch,) if batch else ()))
    total = db.scalar(select(func.count()).select_from(Customer).where(*where)) or 0
    waiting = (
        db.scalar(select(func.count()).select_from(Customer).where(*where, website_waiting())) or 0
    )
    page, pages = _paging(total, page)
    customers = db.scalars(
        select(Customer)
        .where(*where)
        .order_by(
            website_waiting().desc(),
            Customer.website_confidence.desc().nulls_last(),
            Customer.company_name,
        )
        .offset((page - 1) * REVIEW_PAGE_SIZE)
        .limit(REVIEW_PAGE_SIZE)
    ).all()
    waiting_ids = set(
        db.scalars(
            select(Customer.id).where(Customer.id.in_([c.id for c in customers]), website_waiting())
        )
    )
    lists = _queue_lists(db, (*_WEBSITE_PENDING, mine(ctx)))
    response = render(
        request,
        "review_websites.html",
        ctx,
        customers=customers,
        error=error,
        counts=_review_counts(db, ctx),
        total=total,
        waiting=waiting,
        waiting_ids=waiting_ids,
        page=page,
        pages=pages,
        page_size=REVIEW_PAGE_SIZE,
        lists=lists,
        list_names={i: n for i, n, _ in lists},
        batch=batch,
    )
    if error:
        response.status_code = 400
    return response


@router.get("/review/websites")
def website_review_page(
    request: Request,
    db: Db,
    ctx: Auth,
    error: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    batch: uuid.UUID | None = None,
) -> Response:
    return _websites_page(request, db, ctx, error, page, batch)


def _profiles_page(
    request: Request,
    db: Db,
    ctx: AuthContext,
    error: str | None,
    page: int = 1,
    batch: uuid.UUID | None = None,
) -> Response:
    pending = (SocialAccount.status == "review", Customer.status != "merged", mine(ctx))
    where = (*pending, *((Customer.batch_id == batch,) if batch else ()))
    total = (
        db.scalar(
            select(func.count())
            .select_from(SocialAccount)
            .join(Customer, Customer.id == SocialAccount.customer_id)
            .where(*where)
        )
        or 0
    )
    page, pages = _paging(total, page)
    rows = db.execute(
        select(SocialAccount, Customer)
        .join(Customer, Customer.id == SocialAccount.customer_id)
        .where(*where)
        .order_by(Customer.company_name, SocialAccount.platform, SocialAccount.match_score.desc())
        .offset((page - 1) * REVIEW_PAGE_SIZE)
        .limit(REVIEW_PAGE_SIZE)
    ).all()
    lists = [
        (batch_id, name, n)
        for batch_id, name, n in db.execute(
            select(ImportBatch.id, ImportBatch.file_name, func.count())
            .join(Customer, Customer.batch_id == ImportBatch.id)
            .join(SocialAccount, SocialAccount.customer_id == Customer.id)
            .where(*pending)
            .group_by(ImportBatch.id, ImportBatch.file_name)
            .order_by(ImportBatch.file_name)
        ).all()
    ]
    response = render(
        request,
        "review_profiles.html",
        ctx,
        rows=rows,
        error=error,
        counts=_review_counts(db, ctx),
        total=total,
        page=page,
        pages=pages,
        page_size=REVIEW_PAGE_SIZE,
        lists=lists,
        list_names={i: n for i, n, _ in lists},
        batch=batch,
    )
    if error:
        response.status_code = 400
    return response


@router.get("/review/profiles")
def profile_review_page(
    request: Request,
    db: Db,
    ctx: Auth,
    page: Annotated[int, Query(ge=1)] = 1,
    batch: uuid.UUID | None = None,
) -> Response:
    return _profiles_page(request, db, ctx, None, page, batch)


@router.post("/review/profiles/{account_id}", dependencies=[Csrf])
def profile_review_action(
    request: Request,
    db: Db,
    ctx: Auth,
    account_id: uuid.UUID,
    action: Annotated[Literal["accept", "reject"], Form()],
    next: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    account = db.get(SocialAccount, account_id)
    if account is None or not may_review(db, ctx, account.customer_id):
        raise HTTPException(status_code=404)  # a rep reviews only the companies they searched
    try:
        decide_profile(
            db, account=account, action=action, user_id=ctx.user_id, ip=client_ip(request)
        )
    except ProfileReviewError as exc:
        db.rollback()
        return _profiles_page(request, db, ctx, str(exc))
    customer = db.get(Customer, account.customer_id)
    if action == "accept" and customer is not None:
        # A run still on its way reads the profile anyway; a finished one continues.
        requeue_after_profile(db, customer=customer, user_id=ctx.user_id, ip=client_ip(request))
    db.commit()
    back = safe_next(next, "/review/profiles", prefix="/review/profiles")
    return RedirectResponse(with_done(back, f"profile_{action}"), status_code=303)


@router.post("/customers/{customer_id}/refresh-social", dependencies=[Csrf])
def refresh_social_action(request: Request, db: Db, ctx: Admin, customer_id: uuid.UUID) -> Response:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    if not refresh_social(db, customer=customer, user_id=ctx.user_id, ip=client_ip(request)):
        raise HTTPException(status_code=409, detail="Research this customer before refreshing")
    db.commit()
    return RedirectResponse(
        f"/customers/{customer.id}/report?done=refresh_started", status_code=303
    )


@router.post("/customers/{customer_id}/profiles", dependencies=[Csrf])
def add_profile_action(
    request: Request,
    db: Db,
    ctx: Admin,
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
    requeue_after_profile(db, customer=customer, user_id=ctx.user_id, ip=client_ip(request))
    db.commit()
    return RedirectResponse(f"/customers/{customer.id}/report?done=profile_added", status_code=303)


@router.post("/review/websites/{customer_id}", dependencies=[Csrf])
def website_review_action(
    request: Request,
    db: Db,
    ctx: Auth,
    customer_id: uuid.UUID,
    action: Annotated[Literal["confirm", "reject", "set_url"], Form()],
    url: Annotated[str, Form(max_length=2048)] = "",
    next: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    customer = db.get(Customer, customer_id)
    if customer is None or not may_review(db, ctx, customer.id):
        raise HTTPException(status_code=404)  # a rep reviews only the companies they searched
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
        return _websites_page(request, db, ctx, str(exc))
    db.commit()
    back = safe_next(next, "/review/websites", prefix="/review/websites")
    return RedirectResponse(with_done(back, f"website_{action}"), status_code=303)
