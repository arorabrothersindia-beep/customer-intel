"""ERP pipeline API (step 10): upload the export, follow the batch, read a report, download the
enriched export.

POST /upload                 import + queue research (lead/admin; X-CSRF-Token header)
GET  /batch/{id}             progress, rejected rows and the ranked call list
GET  /customer/{id}/report   one customer's research, report and pitch (JSON)
GET  /batch/{id}/export      the uploaded columns plus the research, as .xlsx (lead/admin)

Research runs in the background worker. Re-uploading the same file updates customers by A/c ID.
"""

import datetime as dt
import re
import uuid
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select

from app import audit
from app.auth.service import AuthContext
from app.models import DataQualityIssue, ImportBatch, ResearchRun
from app.reports.erp_export import batch_customers, erp_export, ranked
from app.reports.erp_facts import history_of
from app.web.deps import AppSettings, Auth, Cipher, CsrfHeader, Db, client_ip, require_role
from app.web.routes_api import intake, research_result

router = APIRouter()
Lead = Annotated[AuthContext, Depends(require_role("admin", "lead"))]

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _batch(db: Db, batch_id: uuid.UUID) -> ImportBatch:
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404)
    return batch


@router.post("/upload", status_code=202, dependencies=[CsrfHeader])
def upload(
    file: UploadFile, request: Request, db: Db, ctx: Lead, cipher: Cipher, settings: AppSettings
) -> Response:
    # Plain def: the import runs in the threadpool, not on the event loop (sec-2).
    data = file.file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="File is too large")
    batch, customers, queued, summary = intake(
        db, cipher, settings, ctx, request, file.filename or "upload.xlsx", data
    )
    warned = db.scalar(
        select(func.count(func.distinct(DataQualityIssue.customer_id))).where(
            DataQualityIssue.customer_id.in_([c.id for c in customers]),
            DataQualityIssue.severity != "info",
            DataQualityIssue.resolved.is_(False),
        )
    )
    return JSONResponse(
        {"batch_id": str(batch.id), "status_url": f"/batch/{batch.id}",
         "imported": summary.imported, "updated": summary.updated, "queued": queued,
         "rejected": (batch.rejected_rows or {}).get("rows", []), "warned": warned or 0,
         "duplicates": summary.duplicates, "suppressed": summary.suppressed},
        status_code=202,
    )  # fmt: skip


@router.get("/batch/{batch_id}")
def batch_status(batch_id: uuid.UUID, db: Db, ctx: Auth) -> dict[str, Any]:
    batch = _batch(db, batch_id)
    customers = batch_customers(db, batch.id)
    ranks = ranked(customers)
    runs: dict[uuid.UUID, ResearchRun] = {}
    for run in db.scalars(
        select(ResearchRun)
        .where(ResearchRun.customer_id.in_([c.id for c in customers]))
        .order_by(ResearchRun.created_at)
    ):
        runs[run.customer_id] = run  # the newest run wins
    progress: dict[str, int] = {}
    for c in customers:
        status = runs[c.id].status if c.id in runs else "not_started"
        progress[status] = progress.get(status, 0) + 1
    today = dt.datetime.now(dt.UTC).date()
    rows: list[dict[str, Any]] = []
    for c in sorted(customers, key=lambda c: (ranks.get(c.id, 10**9), c.source_row)):
        run = runs.get(c.id)
        rows.append(
            {"rank": ranks.get(c.id), "id": str(c.id), "row": c.source_row,
             "account": c.external_ref, "company": c.trading_name or c.company_name,
             "segment": c.segment, "order_history": history_of(db, c, today),
             "priority": c.priority_score,
             "priority_reasons": [p["reason"] for p in (c.priority_parts or {}).get("parts", [])],
             "website": c.resolved_website, "website_status": c.website_status,
             "website_confidence": c.website_confidence,
             "status": run.status if run else "not_started",
             "cost_inr": str(run.cost_inr) if run else "0",
             "report_url": f"/customer/{c.id}/report"}
        )  # fmt: skip
    total = sum((r.cost_inr for r in runs.values()), Decimal(0))
    return {
        "id": str(batch.id),
        "file": batch.file_name,
        "research_status": batch.research_status,
        "rows": batch.row_count,
        "customers": len(customers),
        "progress": progress,
        "rejected": (batch.rejected_rows or {}).get("rows", []),
        **(
            {}  # spend is for leads and admins, as on every page (audit L2)
            if ctx.role == "rep"
            else {
                "cost_inr": str(total),
                "cost_per_customer_inr": (
                    str(round(total / len(customers), 4)) if customers else "0"
                ),
            }
        ),
        "ranked": rows,
    }


@router.get("/customer/{customer_id}/report")
def customer_report(customer_id: uuid.UUID, db: Db, ctx: Auth) -> dict[str, Any]:
    return research_result(customer_id, db)


@router.get("/batch/{batch_id}/export")
def batch_export(
    batch_id: uuid.UUID, request: Request, db: Db, ctx: Lead, cipher: Cipher
) -> Response:
    batch = _batch(db, batch_id)
    data, count = erp_export(db, cipher, batch.id, str(request.base_url).rstrip("/"))
    audit.record(
        db, tenant_id=ctx.tenant_id, user_id=ctx.user_id, action="batch.erp_exported",
        target=str(batch.id), ip=client_ip(request), details={"rows": count},
    )  # fmt: skip
    db.commit()
    stem = re.sub(r"[^\w .-]+", "", batch.file_name.rsplit(".", 1)[0])[:80].strip() or "customers"
    return Response(
        data,
        media_type=XLSX,
        headers={"Content-Disposition": f'attachment; filename="{stem} - researched.xlsx"'},
    )
