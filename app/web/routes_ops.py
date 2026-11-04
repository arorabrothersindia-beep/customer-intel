import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import select

from app.auth.service import AuthContext
from app.models import Customer, LLMCall, ProviderCall, ResearchRun, RunStep
from app.ops import costs, quality
from app.ops.health import snapshot
from app.web.deps import AppSettings, Db, render, require_role

router = APIRouter(prefix="/admin")
Admin = Annotated[AuthContext, Depends(require_role("admin"))]
COST_PERIODS = (1, 7, 30, 90)


@router.get("/health")
def health_page(request: Request, db: Db, ctx: Admin, settings: AppSettings) -> Response:
    return render(request, "health.html", ctx, s=snapshot(db, settings), settings=settings)


@router.get("/quality")
def quality_page(
    request: Request,
    db: Db,
    ctx: Admin,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> Response:
    """How often people agree with the research, and where it fails (D73)."""
    return render(
        request, "quality.html", ctx, q=quality.report(db, days=days), periods=quality.PERIODS
    )


@router.get("/costs")
def costs_page(
    request: Request,
    db: Db,
    ctx: Admin,
    settings: AppSettings,
    days: Annotated[int, Query(ge=1, le=90)] = 30,
) -> Response:
    report = costs.report(db, days=days)
    return render(request, "costs.html", ctx, c=report, periods=COST_PERIODS, settings=settings)


@router.get("/runs/{run_id}")
def run_trace(request: Request, db: Db, ctx: Admin, run_id: uuid.UUID) -> Response:
    run = db.get(ResearchRun, run_id)
    if run is None:
        raise HTTPException(status_code=404)
    customer = db.get(Customer, run.customer_id)
    steps = db.scalars(select(RunStep).where(RunStep.run_id == run_id).order_by(RunStep.started_at))
    provider_calls = db.scalars(
        select(ProviderCall).where(ProviderCall.run_id == run_id).order_by(ProviderCall.created_at)
    )
    llm_calls = db.scalars(
        select(LLMCall).where(LLMCall.run_id == run_id).order_by(LLMCall.created_at)
    )
    return render(
        request,
        "run_trace.html",
        ctx,
        run=run,
        customer=customer,
        steps=list(steps),
        provider_calls=list(provider_calls),
        llm_calls=list(llm_calls),
    )
