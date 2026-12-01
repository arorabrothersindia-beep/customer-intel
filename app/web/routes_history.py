"""Research history pages (D117): Recent Research for every role, a customer's snapshots opened
and compared, and Fetch Latest Details."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response

from app.auth.service import AuthContext
from app.models import Customer, ResearchSnapshot
from app.research import changes as rules
from app.research.queue import fetch_latest, research_busy
from app.web import history
from app.web.deps import Auth, Csrf, Db, client_ip, render, require_role, with_done

router = APIRouter()
Admin = Annotated[AuthContext, Depends(require_role("admin"))]
PageNo = Annotated[int, Query(ge=1, le=10_000)]


def _customer(db: Db, customer_id: uuid.UUID) -> Customer:
    customer = db.get(Customer, customer_id)
    if customer is None or customer.status == "merged":
        raise HTTPException(status_code=404)
    return customer


@router.get("/research/changes")
@router.get("/research/history")
def removed_page(ctx: Auth) -> Response:
    """Change Detection and Customer History were removed (D121); old links land here."""
    return RedirectResponse("/research/recent", status_code=303)


@router.get("/research/recent")
def recent_page(request: Request, db: Db, ctx: Auth, page: PageNo = 1) -> Response:
    """Every research pass, newest first: who asked and how it went."""
    return render(
        request, "research_recent.html", ctx, p=history.recent_research(db, ctx.tenant_id, page)
    )


def _logos(
    older: ResearchSnapshot | None, newer: ResearchSnapshot
) -> tuple[str | None, str | None]:
    from app.research.snapshots import logo_data_uri

    return (logo_data_uri(older.logo_png) if older else None), logo_data_uri(newer.logo_png)


@router.get("/customers/{customer_id}/history/compare")
def compare_page(
    request: Request,
    db: Db,
    ctx: Auth,
    customer_id: uuid.UUID,
    a: uuid.UUID,
    b: uuid.UUID,
) -> Response:
    """Two of a customer's research passes side by side, field by field, older on the left."""
    customer = _customer(db, customer_id)
    first, second = history.snapshot_of(db, customer, a), history.snapshot_of(db, customer, b)
    if first is None or second is None:
        raise HTTPException(status_code=404)
    older, newer = sorted((first, second), key=lambda s: s.created_at)
    passes = history.customer_passes(db, customer)
    return render(
        request, "snapshot.html", ctx, customer=customer, snap=newer, older=older,
        rows=history.compare(older, newer) if older.id != newer.id else [],
        logos=_logos(older, newer), passes=passes,
        names=history.user_names(db, ctx.tenant_id),
    )  # fmt: skip


@router.get("/customers/{customer_id}/history/{snapshot_id}")
def snapshot_page(
    request: Request, db: Db, ctx: Auth, customer_id: uuid.UUID, snapshot_id: uuid.UUID
) -> Response:
    """One research pass as it was recorded: every field."""
    customer = _customer(db, customer_id)
    snap = history.snapshot_of(db, customer, snapshot_id)
    if snap is None:
        raise HTTPException(status_code=404)
    previous = history.previous_of(db, snap)
    return render(
        request, "snapshot.html", ctx, customer=customer, snap=snap, older=None,
        previous=previous, fields=history.snapshot_fields(snap), logos=_logos(previous, snap),
        passes=history.customer_passes(db, customer), stale=[
            rules.FIELDS[f][0] for f in snap.stale_fields if f in rules.FIELDS
        ], names=history.user_names(db, ctx.tenant_id),
    )  # fmt: skip


@router.post("/customers/{customer_id}/fetch-latest", dependencies=[Csrf])
def fetch_latest_action(request: Request, db: Db, ctx: Admin, customer_id: uuid.UUID) -> Response:
    """Fetch Latest Details: research the company again from the website crawl onward. Never
    while a pass is queued or running; the page says so instead."""
    customer = _customer(db, customer_id)
    back = f"/customers/{customer.id}/report"
    if research_busy(db, customer.id):
        return RedirectResponse(with_done(back, "fetch_busy"), status_code=303)
    if not fetch_latest(db, customer=customer, user_id=ctx.user_id, ip=client_ip(request)):
        raise HTTPException(status_code=409, detail="Research this company first")
    db.commit()
    return RedirectResponse(with_done(back, "fetch_started"), status_code=303)
