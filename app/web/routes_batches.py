import uuid
from collections import Counter
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import ColumnElement, exists, func, or_, select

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
    SocialAccount,
)
from app.reports.profile import latest_profile
from app.research.budget import estimate
from app.research.queue import TERMINAL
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
}


def _batch_or_404(db: Db, batch_id: uuid.UUID) -> ImportBatch:
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404)
    return batch


@router.get("/")
def home() -> Response:
    return RedirectResponse("/batches", status_code=303)


def _lists_page(request: Request, db: Db, ctx: AuthContext, error: str | None) -> Response:
    """Customer lists, with research progress and the first-run checklist."""
    batches = db.scalars(select(ImportBatch).order_by(ImportBatch.created_at.desc())).all()
    progress: dict[uuid.UUID, tuple[int, int]] = {}
    for batch_id, finished, total in db.execute(
        select(
            ResearchRun.batch_id,
            func.count().filter(ResearchRun.status.in_(TERMINAL)),
            func.count(),
        ).group_by(ResearchRun.batch_id)
    ).all():
        progress[batch_id] = (finished, total)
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
async def upload(
    request: Request, db: Db, ctx: Lead, cipher: Cipher, settings: AppSettings, file: UploadFile
) -> Response:
    data = await file.read(settings.max_upload_bytes + 1)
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


@router.get("/batches/{batch_id}/progress")
def batch_progress(db: Db, ctx: Auth, batch_id: uuid.UUID) -> dict[str, object]:
    """Live research progress for the list page (polled while research runs)."""
    batch = _batch_or_404(db, batch_id)
    counts = dict(
        db.execute(
            select(ResearchRun.status, func.count())
            .where(ResearchRun.batch_id == batch.id)
            .group_by(ResearchRun.status)
        ).all()
    )
    spent = db.scalar(
        select(func.coalesce(func.sum(ResearchRun.cost_inr), 0)).where(
            ResearchRun.batch_id == batch.id
        )
    )
    return {
        "status": batch.research_status,
        "finished": sum(n for status, n in counts.items() if status in TERMINAL),
        "total": sum(counts.values()),
        "review": counts.get("review", 0),
        "spent": f"{spent:.2f}",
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
    batch = _batch_or_404(db, batch_id)
    if batch.status != "uploaded":
        return RedirectResponse(f"/batches/{batch.id}", status_code=303)
    form = await request.form()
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


CUSTOMER_PAGE_SIZE = 100
CUSTOMER_FILTERS: dict[str, str] = {
    "all": "All",
    "reports": "Report ready",
    "review": "Needs review",
    "failed": "Failed",
    "needs_fix": "Needs fixing",
    "not_started": "Not started",
}
CUSTOMER_SORTS: dict[str, str] = {
    "name": "Name",
    "quality": "Needs attention first",
    "row": "File order",
}


def _customer_filter(name: str) -> ColumnElement[bool] | None:
    latest = (
        select(ResearchRun.status)
        .where(ResearchRun.customer_id == Customer.id)
        .order_by(ResearchRun.created_at.desc())
        .limit(1)
        .correlate(Customer)
        .scalar_subquery()
    )
    has_run = exists().where(ResearchRun.customer_id == Customer.id)
    return {
        "reports": exists().where(Report.customer_id == Customer.id),
        "review": or_(latest == "review", Customer.website_status.in_(("review", "missing"))),
        "failed": latest == "failed",
        "needs_fix": Customer.status == "needs_fix",
        "not_started": ~has_run,
    }.get(name)


def _customer_search(q: str) -> ColumnElement[bool]:
    like = f"%{q.strip()}%"
    return or_(
        Customer.company_name.ilike(like),
        Customer.city.ilike(like),
        Customer.country.ilike(like),
        Customer.business_domain.ilike(like),
        Customer.resolved_website.ilike(like),
        Customer.external_ref.ilike(like),
    )


@router.get("/batches/{batch_id}")
def batch_page(
    request: Request,
    db: Db,
    ctx: Auth,
    batch_id: uuid.UUID,
    settings: AppSettings,
    q: Annotated[str, Query(max_length=200)] = "",
    show: str = "all",
    sort: str = "name",
    page: Annotated[int, Query(ge=1)] = 1,
) -> Response:
    batch = _batch_or_404(db, batch_id)
    show = show if show in CUSTOMER_FILTERS else "all"
    sort = sort if sort in CUSTOMER_SORTS else "name"
    in_list = Customer.batch_id == batch.id
    searched = [in_list] + ([_customer_search(q)] if q.strip() else [])
    filter_counts = {
        key: db.scalar(
            select(func.count())
            .select_from(Customer)
            .where(*searched, *([cond] if (cond := _customer_filter(key)) is not None else []))
        )
        or 0
        for key in CUSTOMER_FILTERS
    }
    chosen = _customer_filter(show)
    where = searched + ([chosen] if chosen is not None else [])
    total = filter_counts[show]
    pages = max(1, -(-total // CUSTOMER_PAGE_SIZE))
    page = min(page, pages)
    order = {
        "name": (
            Customer.company_name.is_(None),
            func.lower(Customer.company_name),
            Customer.source_row,
        ),
        "quality": (Customer.quality_score, Customer.source_row),
        "row": (Customer.source_row,),
    }[sort]
    customers = db.scalars(
        select(Customer)
        .where(*where)
        .order_by(*order)
        .offset((page - 1) * CUSTOMER_PAGE_SIZE)
        .limit(CUSTOMER_PAGE_SIZE)
    ).all()
    page_ids = [c.id for c in customers]

    def link(**changes: object) -> str:
        params = {"q": q, "show": show, "sort": sort, "page": page} | changes
        defaults = {"q": "", "show": "all", "sort": "name", "page": 1}
        query = urlencode({k: v for k, v in params.items() if v != defaults[k]})
        return f"/batches/{batch.id}" + (f"?{query}" if query else "") + "#customers"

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
    run_counts = dict(
        db.execute(
            select(ResearchRun.status, func.count())
            .where(ResearchRun.batch_id == batch.id)
            .group_by(ResearchRun.status)
        ).all()
    )
    latest_runs = {
        run.customer_id: run
        for run in db.scalars(
            select(ResearchRun)
            .where(ResearchRun.batch_id == batch.id, ResearchRun.customer_id.in_(page_ids))
            .order_by(ResearchRun.created_at)
        ).all()
    }
    profiles: dict[uuid.UUID, list[SocialAccount]] = {}
    for account in db.scalars(
        select(SocialAccount)
        .join(Customer, Customer.id == SocialAccount.customer_id)
        .where(SocialAccount.customer_id.in_(page_ids), SocialAccount.status != "rejected")
        .order_by(SocialAccount.platform)
    ):
        profiles.setdefault(account.customer_id, []).append(account)
    reports = dict(
        db.execute(
            select(Report.customer_id, func.max(Report.version))
            .where(Report.customer_id.in_(page_ids))
            .group_by(Report.customer_id)
        ).all()
    )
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
    return render(
        request,
        "batch.html",
        ctx,
        batch=batch,
        customers=customers,
        q=q,
        show=show,
        sort=sort,
        page=page,
        pages=pages,
        total=total,
        page_size=CUSTOMER_PAGE_SIZE,
        filters=CUSTOMER_FILTERS,
        filter_counts=filter_counts,
        sorts=CUSTOMER_SORTS,
        link=link,
        duplicates_total=duplicates_total,
        cost_estimate=cost_estimate,
        per_customer_cap=cap,
        limit_reached=limit_reached,
        status_counts=status_counts,
        avg_score=round(float(avg_score)) if avg_score is not None else None,
        issue_counts=issue_counts,
        duplicates=duplicates,
        by_id=by_id,
        rejected=batch.rejected_rows.get("rows", []),
        can_edit=ctx.role in ("admin", "lead"),
        run_counts=run_counts,
        latest_runs=latest_runs,
        spent=spent,
        not_yet_researched=not_yet_researched or 0,
        profiles=profiles,
        reports=reports,
    )


@router.post("/duplicates/{candidate_id}", dependencies=[Csrf])
def duplicate_action(
    request: Request,
    db: Db,
    ctx: Lead,
    candidate_id: uuid.UUID,
    action: Annotated[Literal["merge", "dismiss"], Form()],
    keep: Annotated[uuid.UUID | None, Form()] = None,
) -> Response:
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
