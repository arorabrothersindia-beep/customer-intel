import uuid
from collections import Counter
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select

from app import audit
from app.admin import settings as tenant_settings
from app.auth.service import AuthContext
from app.intake.mapping import MappingError, suggest_mapping, validate_mapping
from app.intake.parse import IntakeError
from app.intake.records import CANONICAL_FIELDS, CanonicalField
from app.intake.service import (
    PREVIEW_ROWS,
    DuplicateResolutionError,
    create_batch,
    import_batch,
    load_table,
    needs_fixing_csv,
    resolve_duplicate,
)
from app.models import (
    Customer,
    DataQualityIssue,
    DuplicateCandidate,
    ImportBatch,
    MappingTemplate,
    Report,
    ResearchRun,
)
from app.reports.profile import latest_profile
from app.research.budget import estimate
from app.research.queue import TERMINAL, customer_run_counts, failed_customers
from app.web import customer_table, saved_views
from app.web.deps import (
    AppSettings,
    Auth,
    Cipher,
    Csrf,
    Db,
    client_ip,
    download_name,
    home_for,
    render,
    require_role,
    user_labels,
)

router = APIRouter()
Lead = Annotated[AuthContext, Depends(require_role("admin", "lead"))]

FIELD_LABELS: dict[CanonicalField, str] = {
    "external_ref": "Customer ID",
    "company_name": "Company",
    "contact_name": "Contact name",
    "phone": "Phone",
    "email": "Email",
    "address": "Address",
    "city": "City",
    "country": "Country",
    "website": "Website",
    "notes": "Notes",
    "segment": "Segment",
    "created_on": "Customer since",
    "last_sale": "Last sale",
    "lead_status": "Lead status",
}


def _batch_or_404(db: Db, batch_id: uuid.UUID) -> ImportBatch:
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404)
    return batch


@router.get("/")
def home(ctx: Auth) -> Response:
    return RedirectResponse(home_for(ctx.role), status_code=303)


def _lists_page(request: Request, db: Db, ctx: AuthContext, error: str | None) -> Response:
    """Customer lists, with research progress and the first-run checklist."""
    # Uploads first, newest first; Ask Culet's chat lookups after them (D104).
    batches = db.scalars(
        select(ImportBatch).order_by(ImportBatch.is_chat, ImportBatch.created_at.desc())
    ).all()
    progress: dict[uuid.UUID, tuple[int, int]] = {
        batch_id: (sum(n for s, n in by.items() if s in TERMINAL), sum(by.values()))
        for batch_id, by in customer_run_counts(db).items()
    }
    reports = dict(
        db.execute(
            select(Customer.batch_id, func.count(func.distinct(Report.customer_id)))
            .join(Customer, Customer.id == Report.customer_id)
            .group_by(Customer.batch_id)
        ).all()
    )
    response = render(
        request,
        "batches.html",
        ctx,
        batches=batches,
        people=user_labels(db),
        progress=progress,
        reports=reports,
        has_profile=latest_profile(db) is not None,
        researched=any(total for _, total in progress.values()),
        error=error,
    )
    if error:
        response.status_code = 400
    return response


@router.get("/batches")
def batches_page(request: Request, db: Db, ctx: Auth) -> Response:
    return _lists_page(request, db, ctx, None)


@router.post("/batches", dependencies=[Csrf])
def upload(
    request: Request, db: Db, ctx: Lead, cipher: Cipher, settings: AppSettings, file: UploadFile
) -> Response:
    # A plain def runs in the threadpool (sec-2): parsing, encrypting and saving a list on
    # the event loop froze every other request of the single web process meanwhile.
    data = file.file.read(settings.max_upload_bytes + 1)
    error: str | None = None
    if len(data) > settings.max_upload_bytes:
        error = f"File is larger than {settings.max_upload_bytes // (1024 * 1024)} MB"
    else:
        try:
            batch, _ = create_batch(
                db,
                cipher,
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                file_name=file.filename or "upload",
                data=data,
                max_rows=settings.max_upload_rows,
                ip=client_ip(request),
            )
        except IntakeError as exc:
            error = str(exc)
        else:
            db.commit()
            return RedirectResponse(f"/batches/{batch.id}/mapping", status_code=303)
    return _lists_page(request, db, ctx, error)


# What a running customer is doing now, from the last step its run finished (as the
# `ui.stage` macro reads it): shown live above the list's progress bar (D74).
STAGES = ("Finding the website", "Reading their pages", "Checking facts", "Writing the pitch",
          "Scoring")  # fmt: skip
_STEP_AT = {"website": 1, "crawl": 1, "social": 1, "collect": 2, "analyze": 3, "report": 3,
            "priority": 4}  # fmt: skip


def stage_of(step: str | None) -> str:
    return STAGES[_STEP_AT.get(step or "", 0)]


def _now_working(db: Db, batch_id: uuid.UUID) -> dict[str, str] | None:
    """The customer research has been on longest, and its stage; None when nothing runs."""
    row = db.execute(
        select(ResearchRun.step, Customer.company_name)
        .join(Customer, Customer.id == ResearchRun.customer_id)
        .where(ResearchRun.batch_id == batch_id, ResearchRun.status == "running")
        .order_by(ResearchRun.started_at)
        .limit(1)
    ).first()
    if row is None:
        return None
    step, name = row
    return {"stage": stage_of(step), "name": name or "a customer"}


@router.get("/batches/{batch_id}/progress")
def batch_progress(db: Db, ctx: Auth, batch_id: uuid.UUID) -> dict[str, object]:
    """Live research progress for the list page (polled while research runs)."""
    batch = _batch_or_404(db, batch_id)
    counts = customer_run_counts(db, batch.id).get(batch.id, Counter())
    spent = db.scalar(
        select(func.coalesce(func.sum(ResearchRun.cost_inr), 0)).where(
            ResearchRun.batch_id == batch.id
        )
    )
    return {
        "status": batch.research_status,
        "finished": sum(n for status, n in counts.items() if status in TERMINAL),
        "total": sum(counts.values()),
        "ready": counts.get("done", 0) + counts.get("partial", 0),
        "review": counts.get("review", 0),
        "queued": counts.get("queued", 0),
        "running": counts.get("running", 0),
        "spent": f"{spent:.2f}",
        "now": _now_working(db, batch.id),
    }


@router.get("/batches/{batch_id}/mapping")
def mapping_page(
    request: Request,
    db: Db,
    ctx: Lead,
    cipher: Cipher,
    settings: AppSettings,
    batch_id: uuid.UUID,
    template: uuid.UUID | None = None,
    error: str | None = None,
) -> Response:
    batch = _batch_or_404(db, batch_id)
    if batch.status != "uploaded":
        return RedirectResponse(f"/batches/{batch.id}", status_code=303)
    table = load_table(cipher, batch, max_rows=settings.max_upload_rows)
    mapping = suggest_mapping(table.headers)
    templates = db.scalars(select(MappingTemplate).order_by(MappingTemplate.name)).all()
    chosen = next((t for t in templates if t.id == template), None)
    if chosen is not None:
        mapping = {h: chosen.column_map.get(h) for h in table.headers}
    # The preview shows contact details to the lead, so it is a PII view.
    audit.record(
        db,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        action="pii.viewed",
        target=str(batch.id),
        ip=client_ip(request),
        details={"purpose": "upload_preview", "rows": min(PREVIEW_ROWS, len(table.rows))},
    )
    db.commit()
    return render(
        request,
        "mapping.html",
        ctx,
        batch=batch,
        headers=table.headers,
        preview=table.rows[:PREVIEW_ROWS],
        mapping=mapping,
        fields=CANONICAL_FIELDS,
        labels=FIELD_LABELS,
        templates=templates,
        template_id=template,
        error=error,
    )


@router.post("/batches/{batch_id}/mapping", dependencies=[Csrf])
async def submit_mapping(
    request: Request,
    db: Db,
    ctx: Lead,
    cipher: Cipher,
    settings: AppSettings,
    batch_id: uuid.UUID,
) -> Response:
    form = await request.form()

    def work() -> Response:  # blocking parse and import: off the event loop (sec-2)
        batch = _batch_or_404(db, batch_id)
        # A double click or second tab waits on this lock, then finds the list imported
        # instead of importing every row twice (audit M3).
        db.refresh(batch, with_for_update=True)
        if batch.status != "uploaded":
            return RedirectResponse(f"/batches/{batch.id}", status_code=303)
        headers = load_table(cipher, batch, max_rows=settings.max_upload_rows).headers
        mapping: dict[str, CanonicalField | None] = {}
        for index, header in enumerate(headers):
            value = form.get(f"col_{index}")
            mapping[header] = next((f for f in CANONICAL_FIELDS if f == value), None)
        try:
            validate_mapping(headers, mapping)
        except MappingError as exc:
            return RedirectResponse(
                f"/batches/{batch.id}/mapping?error={quote(str(exc), safe='')}", status_code=303
            )

        template_name = form.get("template_name")
        if isinstance(template_name, str) and template_name.strip():
            name = template_name.strip()[:100]
            existing = db.scalar(select(MappingTemplate).where(MappingTemplate.name == name))
            if existing is None:
                db.add(
                    MappingTemplate(
                        tenant_id=ctx.tenant_id,
                        name=name,
                        column_map=dict(mapping),
                        created_by=ctx.user_id,
                    )
                )
            else:
                existing.column_map = dict(mapping)

        import_batch(
            db,
            cipher,
            batch=batch,
            mapping=mapping,
            user_id=ctx.user_id,
            max_rows=settings.max_upload_rows,
            ip=client_ip(request),
        )
        db.commit()
        return RedirectResponse(f"/batches/{batch.id}?done=imported", status_code=303)

    return await run_in_threadpool(work)


@router.get("/batches/{batch_id}")
def batch_page(
    request: Request,
    db: Db,
    ctx: Auth,
    batch_id: uuid.UUID,
    settings: AppSettings,
    q: Annotated[str, Query(max_length=200)] = "",
    show: str = "all",
    sort: str = "priority",
    page: Annotated[int, Query(ge=1)] = 1,
    issue: Annotated[str, Query(max_length=40)] = "",
    view: Literal["table", "board"] = "table",
    trade: Annotated[list[str] | None, Query(max_length=40)] = None,
    owner: Annotated[str, Query(max_length=40)] = "",
) -> Response:
    trade = trade or []
    batch = _batch_or_404(db, batch_id)
    cp = customer_table.load_page(
        db, scope=[Customer.batch_id == batch.id], base_url=f"/batches/{batch.id}",
        q=q, show=show, sort=sort, page=page, issue=issue, trade=trade, view=view,
        owner=owner, me=ctx.user_id,
    )  # fmt: skip
    board = customer_table.load_board(db, batch_id=batch.id) if view == "board" else None
    status_counts = Counter(
        dict(
            db.execute(
                select(Customer.status, func.count())
                .where(Customer.batch_id == batch.id)
                .group_by(Customer.status)
            ).all()
        )
    )
    avg_score = db.scalar(
        select(func.avg(Customer.quality_score)).where(Customer.batch_id == batch.id)
    )
    issue_counts = db.execute(
        select(DataQualityIssue.code, DataQualityIssue.severity, func.count())
        .join(Customer, Customer.id == DataQualityIssue.customer_id)
        .where(Customer.batch_id == batch.id)
        .group_by(DataQualityIssue.code, DataQualityIssue.severity)
        .order_by(func.count().desc())
    ).all()
    open_duplicates = (
        DuplicateCandidate.batch_id == batch.id,
        DuplicateCandidate.status == "open",
    )
    duplicates = db.scalars(select(DuplicateCandidate).where(*open_duplicates).limit(200)).all()
    duplicates_total = (
        db.scalar(select(func.count()).select_from(DuplicateCandidate).where(*open_duplicates)) or 0
    )
    involved = {c.customer_a_id for c in duplicates} | {c.customer_b_id for c in duplicates}
    by_id = {c.id: c for c in db.scalars(select(Customer).where(Customer.id.in_(involved))).all()}
    run_counts = dict(customer_run_counts(db, batch.id).get(batch.id, Counter()))
    not_yet_researched = db.scalar(
        select(func.count())
        .select_from(Customer)
        .where(
            Customer.batch_id == batch.id,
            Customer.status == "ready",
            Customer.suppressed.is_(False),
            Customer.id.not_in(
                select(ResearchRun.customer_id).where(
                    ResearchRun.batch_id == batch.id, ResearchRun.status != "cancelled"
                )
            ),
        )
    )
    spent = db.scalar(
        select(func.coalesce(func.sum(ResearchRun.cost_inr), 0)).where(
            ResearchRun.batch_id == batch.id
        )
    )
    cap = tenant_settings.customer_cap(db, batch.tenant_id, settings.per_customer_cap_inr)
    cost_estimate = (
        estimate(db, customers=not_yet_researched, per_customer_cap=cap)
        if not_yet_researched
        else None
    )
    limit_reached = (
        batch.research_status == "paused"
        and batch.budget_cap_inr is not None
        and Decimal(spent or 0) >= batch.budget_cap_inr
    )
    working = db.execute(
        select(ResearchRun, Customer)
        .join(Customer, Customer.id == ResearchRun.customer_id)
        .where(ResearchRun.batch_id == batch.id, ResearchRun.status == "running")
        .order_by(ResearchRun.started_at)
        .limit(6)
    ).all()
    return render(
        request,
        "batch.html",
        ctx,
        batch=batch,
        views=saved_views.mine(db, ctx.user_id, f"/batches/{batch.id}"),
        uploader=user_labels(db).get(batch.uploaded_by),
        cp=cp,
        board=board,
        working=working,
        minutes_left=_minutes_left(db, batch, settings.worker_concurrency),
        duplicates_total=duplicates_total,
        cost_estimate=cost_estimate,
        per_customer_cap=cap,
        limit_reached=limit_reached,
        failed_count=len(failed_customers(db, batch)),
        status_counts=status_counts,
        avg_score=round(float(avg_score)) if avg_score is not None else None,
        issue_counts=issue_counts,
        duplicates=duplicates,
        by_id=by_id,
        rejected=batch.rejected_rows.get("rows", []),
        can_edit=ctx.role in ("admin", "lead"),
        run_counts=run_counts,
        spent=spent,
        not_yet_researched=not_yet_researched or 0,
    )


def _minutes_left(db: Db, batch: ImportBatch, workers: int) -> int | None:
    """Rough time to finish: the average run so far, times what is left, over the workers.
    None until two customers have finished, or when nothing is running."""
    if batch.research_status != "running":
        return None
    finished = db.execute(
        select(func.count(), func.avg(ResearchRun.finished_at - ResearchRun.started_at)).where(
            ResearchRun.batch_id == batch.id,
            ResearchRun.finished_at.is_not(None),
            ResearchRun.started_at.is_not(None),
        )
    ).one()
    left = db.scalar(
        select(func.count()).where(
            ResearchRun.batch_id == batch.id, ResearchRun.status.in_(("queued", "running"))
        )
    )
    if finished[0] < 2 or finished[1] is None or not left:
        return None
    per_run = finished[1].total_seconds()
    return max(1, round(per_run * -(-left // max(workers, 1)) / 60))


@router.post("/duplicates/{candidate_id}", dependencies=[Csrf])
def duplicate_action(
    request: Request,
    db: Db,
    ctx: Lead,
    candidate_id: uuid.UUID,
    action: Annotated[Literal["merge", "dismiss"], Form()],
    keep: Annotated[uuid.UUID | None, Form()] = None,
) -> Response:
    if db.get(DuplicateCandidate, candidate_id) is None:
        raise HTTPException(status_code=404)
    try:
        candidate = resolve_duplicate(
            db,
            candidate_id=candidate_id,
            action=action,
            keep_id=keep,
            user_id=ctx.user_id,
            ip=client_ip(request),
        )
    except DuplicateResolutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    done = "duplicate_merged" if action == "merge" else "duplicate_dismissed"
    return RedirectResponse(f"/batches/{candidate.batch_id}?done={done}#attention", status_code=303)


@router.get("/batches/{batch_id}/needs-fixing.csv")
def needs_fixing(request: Request, db: Db, ctx: Lead, batch_id: uuid.UUID) -> Response:
    batch = _batch_or_404(db, batch_id)
    body = needs_fixing_csv(db, batch.id)
    audit.record(
        db,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        action="export.needs_fixing",
        target=str(batch.id),
        ip=client_ip(request),
    )
    db.commit()
    return Response(
        content="﻿" + body,  # BOM so Excel opens UTF-8 correctly
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": "attachment; filename="
            f'"{download_name(batch.file_name, "rows-to-fix", "csv")}"'
        },
    )
