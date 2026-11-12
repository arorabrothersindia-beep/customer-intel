"""JSON API for research: start one company, start a CSV batch, read a result.

Research runs in the background worker, never in the request. Requests use the signed-in
session; writes also need the session's CSRF token in an X-CSRF-Token header (GET
/research/token returns it). A single company goes through the same intake as an upload (a
one-row list), so duplicate checks, opt-outs and data-quality rules apply as usual.
"""

import csv
import io
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth.service import AuthContext
from app.intake.mapping import MappingError, suggest_mapping
from app.intake.parse import IntakeError
from app.intake.service import ImportSummary, create_batch, import_batch, load_table
from app.models import Customer, ImportBatch, ResearchRun, SocialAccount
from app.reports.generate import audit_pitch
from app.reports.view import build_view, latest_report
from app.research.company_profile import build_profile
from app.research.queue import queue_customers
from app.web.deps import AppSettings, Auth, Cipher, CsrfHeader, Db, client_ip, require_role

router = APIRouter(prefix="/research")
Lead = Annotated[AuthContext, Depends(require_role("admin", "lead"))]


class ResearchIn(BaseModel):
    company: str = Field(min_length=1, max_length=300)
    country: str | None = Field(default=None, max_length=60)
    city: str | None = Field(default=None, max_length=120)
    website: str | None = Field(default=None, max_length=2048)


def intake(
    db: Db, cipher: Cipher, settings: AppSettings, ctx: AuthContext, request: Request,
    file_name: str, data: bytes,
) -> tuple[ImportBatch, list[Customer], int, ImportSummary]:  # fmt: skip
    """Upload, map with the suggested columns, import and queue."""
    try:
        batch, _ = create_batch(
            db, cipher, tenant_id=ctx.tenant_id, user_id=ctx.user_id, file_name=file_name,
            data=data, max_rows=settings.max_upload_rows, ip=client_ip(request),
        )  # fmt: skip
        db.flush()
        headers = load_table(cipher, batch, max_rows=settings.max_upload_rows).headers
        summary = import_batch(
            db, cipher, batch=batch, mapping=suggest_mapping(headers), user_id=ctx.user_id,
            max_rows=settings.max_upload_rows, ip=client_ip(request),
        )  # fmt: skip
    except (IntakeError, MappingError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    customers = list(
        db.scalars(
            select(Customer).where(Customer.batch_id == batch.id).order_by(Customer.source_row)
        )
    )
    queued = queue_customers(db, customers=customers, user_id=ctx.user_id, ip=client_ip(request))
    db.commit()
    return batch, customers, queued, summary


@router.get("/token")
def csrf_token(ctx: Auth) -> dict[str, str]:
    """The CSRF token for this session, to send as X-CSRF-Token on POST requests."""
    return {"csrf_token": ctx.csrf_token}


@router.post("", status_code=202, dependencies=[CsrfHeader])
def research_company(
    body: ResearchIn, request: Request, db: Db, ctx: Lead, cipher: Cipher, settings: AppSettings
) -> Response:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Company", "City", "Country", "Website"])
    writer.writerow([body.company, body.city or "", body.country or "", body.website or ""])
    name = f"API {body.company[:80]}.csv"
    _, customers, queued, _summary = intake(
        db, cipher, settings, ctx, request, name, buffer.getvalue().encode()
    )
    if not customers:
        raise HTTPException(status_code=400, detail="The company could not be imported")
    customer = customers[0]
    return JSONResponse(
        {"id": str(customer.id), "status_url": f"/research/{customer.id}", "queued": bool(queued),
         "status": customer.status, "suppressed": customer.suppressed},
        status_code=202,
    )  # fmt: skip


@router.post("/batch", status_code=202, dependencies=[CsrfHeader])
def research_batch(
    file: UploadFile, request: Request, db: Db, ctx: Lead, cipher: Cipher, settings: AppSettings
) -> Response:
    # Plain def: the import runs in the threadpool, not on the event loop (sec-2).
    data = file.file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="File is too large")
    batch, customers, queued, _summary = intake(
        db, cipher, settings, ctx, request, file.filename or "upload.csv", data
    )
    return JSONResponse(
        {"batch_id": str(batch.id), "imported": len(customers), "queued": queued,
         "rejected_rows": len((batch.rejected_rows or {}).get("rows", [])),
         "customers": [{"id": str(c.id), "status_url": f"/research/{c.id}"} for c in customers]},
        status_code=202,
    )  # fmt: skip


@router.get("/{customer_id}")
def research_result_route(customer_id: uuid.UUID, db: Db, ctx: Auth) -> dict[str, Any]:
    result = research_result(customer_id, db)
    if ctx.role == "rep":  # spend is for leads and admins, as on every page (audit L2)
        result.pop("cost_inr", None)
    return result


def research_result(customer_id: uuid.UUID, db: Db) -> dict[str, Any]:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    run = db.scalars(
        select(ResearchRun)
        .where(ResearchRun.customer_id == customer.id)
        .order_by(ResearchRun.created_at.desc())
        .limit(1)
    ).first()
    accounts = db.scalars(
        select(SocialAccount).where(SocialAccount.customer_id == customer.id)
    ).all()
    report = latest_report(db, customer.id)
    signals = customer.website_signals or {}
    return {
        "id": str(customer.id),
        "company": customer.company_name,
        "country": customer.country,
        "status": run.status if run else "not_started",
        "step": run.step if run else None,
        "cost_inr": str(run.cost_inr) if run else "0",
        "gaps": list((run.gaps or {}).get("items", [])) if run else [],
        "website": {
            "url": customer.resolved_website,
            "status": customer.website_status,
            "confidence": customer.website_confidence,
            "source": customer.website_source,
            "candidates": signals.get("candidates", []),
        },
        "profile": build_profile(db, customer, run.id if run else None).model_dump(),
        "social_accounts": [
            {
                "platform": a.platform,
                "handle": a.handle,
                "url": a.url,
                "status": a.status,
                "resolves": (a.match_signals or {}).get("resolves"),
                "activity": a.activity,
                "followers": a.followers,
            }
            for a in accounts
            if a.account_type != "personal"
        ],
        "analysis": run.analysis if run else None,
        "report": _report(db, customer, report),
    }


def _report(db: Db, customer: Customer, report: Any) -> dict[str, Any] | None:
    if report is None:
        return None
    view = build_view(db, customer, report)
    pitch: dict[str, Any] = dict(report.pitch or {})
    statuses = {str(c.id): c.status for items in view.claims_by_field.values() for c in items}
    return {
        "version": report.version,
        "created_at": report.created_at.isoformat(),
        "summary": report.summary,
        "opportunities": [
            {
                "rank": o.rank,
                "product_ref": o.product_ref,
                "product": o.product_name,
                "title": o.title,
                "rationale": o.rationale,
                "inferred": o.inferred,
            }
            for o in view.opportunities
        ],
        "pitch": {
            k: pitch.get(k)
            for k in ("opener", "talking_points", "personal_points", "call_script", "objections")
        },
        "pitch_audit": audit_pitch(pitch, statuses) if pitch else [],
        "facts": [
            {
                "number": c.number,
                "field": c.field,
                "text": c.text,
                "status": c.status,
                "evidence": [{"url": e.url, "quote": e.quote} for e in c.evidence if e.quote_found],
            }
            for items in view.claims_by_field.values()
            for c in items
        ],
    }
