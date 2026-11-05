"""Report files (PDF, DOCX), batch exports (XLSX, CSV) and the claim audit sample (FR-17)."""

import csv
import importlib
import io
import random
import uuid
from collections.abc import Sequence
from typing import Any

from docx import Document
from docx.shared import Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.models import (
    Claim,
    Customer,
    Evidence,
    Opportunity,
    Report,
    ResearchRun,
    SocialAccount,
    SocialPost,
    Source,
)
from app.reports.erp_facts import ERP_FIELD
from app.reports.view import CitedView, ReportView
from app.sources.base import as_dict


class PdfUnavailableError(RuntimeError):
    """WeasyPrint's native libraries are missing (e.g. on the Windows dev machine)."""


def cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection; keep numbers as numbers."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def render_pdf(html: str) -> bytes:
    try:  # native libraries (Pango): import only when used, so the app runs without them
        weasyprint: Any = importlib.import_module("weasyprint")
    except OSError as exc:
        raise PdfUnavailableError("PDF export runs in the Docker deployment") from exc
    return bytes(weasyprint.HTML(string=html).write_pdf())


def render_docx(v: ReportView) -> bytes:
    doc = Document()
    normal: Any = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10.5)

    def refs(numbers: list[int]) -> str:
        return "".join(f" [{n}]" for n in numbers)

    def muted(paragraph_text: str) -> None:
        run = doc.add_paragraph().add_run(paragraph_text)
        run.font.size = Pt(8.5)
        run.font.color.rgb = RGBColor(0x5C, 0x65, 0x77)

    def cited(item: CitedView | None, style: str | None = None) -> None:
        if item:
            doc.add_paragraph(item.text + refs(item.refs), style=style)

    c = v.customer
    doc.add_heading(c.company_name or "Customer", level=0)
    place = " ".join(filter(None, (c.city, c.country)))
    made = f"report v{v.report.version}, {v.report.created_at:%d %b %Y}"
    muted(" · ".join(x for x in (c.resolved_website, place, made) if x))
    muted(
        "Facts come from the customer's own website and social posts, each with its source. "
        "Verified = quoted word for word and checked. "
        "Inferred = suggested or read from an image."
    )

    doc.add_heading("Summary", level=1)
    if v.summary:
        cited(v.summary)
    else:
        muted("No summary: not enough verified facts.")

    doc.add_heading("Opportunities", level=1)
    for o in v.opportunities:
        p = doc.add_paragraph(style="List Number")
        p.add_run(o.title).bold = True
        p.add_run(f"  ({o.product_name}, {o.product_ref}){'  inferred' if o.inferred else ''}")
        doc.add_paragraph(o.rationale + refs(o.refs))
    if not v.opportunities:
        muted("No opportunities could be backed by facts and matched to a product.")

    doc.add_heading("Pitch", level=1)
    cited(v.opener)
    if v.talking_points:
        doc.add_heading("Talking points", level=2)
        for point in v.talking_points:
            cited(point, "List Bullet")
    if v.objections:
        doc.add_heading("Likely objections", level=2)
        for o in v.objections:
            doc.add_paragraph().add_run(f"“{o['objection']}”").bold = True
            doc.add_paragraph(str(o["response"]) + refs(o.get("refs", [])))

    doc.add_heading("Business profile and sources", level=1)
    for label, items in v.claims_by_field.items():
        doc.add_heading(label, level=2)
        for claim in items:
            tag = claim.status + (", from image" if claim.basis == "image" else "")
            doc.add_paragraph(f"[{claim.number}] {claim.text} ({tag})")
            for e in claim.evidence:
                if e.quote_found or e.image_description:
                    text = f"“{e.quote}”" if e.quote else f"Image: {e.image_description}"
                    muted(f"    {text} — {e.label}{f' {e.url}' if e.url else ''}")
    if v.gaps:
        doc.add_heading("Gaps", level=1)
        for gap in v.gaps:
            doc.add_paragraph(gap, style="List Bullet")
    if v.issues:
        doc.add_heading("Data quality fixes", level=1)
        for issue in v.issues:
            doc.add_paragraph(issue.suggestion, style="List Bullet")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


BATCH_COLUMNS = [
    "source_row", "external_ref", "company", "city", "country", "quality_score", "website",
    "website_status", "profiles", "research_status", "verified_facts", "inferred_facts",
    "top_opportunity", "opportunity_product", "opener", "gaps", "report_url",
]  # fmt: skip


def batch_rows(
    db: Session,
    batch_id: uuid.UUID | None,
    base_url: str,
    customer_ids: Sequence[uuid.UUID] | None = None,
) -> list[list[Any]]:
    """Export rows for a whole list, or for chosen customers (any list) when ids are given."""
    scope = (
        Customer.id.in_(customer_ids) if customer_ids is not None else Customer.batch_id == batch_id
    )
    customers = db.scalars(
        select(Customer)
        .where(scope, Customer.status != "merged")
        .order_by(Customer.batch_id, Customer.source_row)
    ).all()
    # Each kind of row once for the whole export (perf-2): five queries per customer made a
    # 5,000-row export run about 25,000 queries inside one request.
    ids = [c.id for c in customers]
    latest_runs: dict[uuid.UUID, ResearchRun] = {
        run.customer_id: run
        for run in db.scalars(
            select(ResearchRun)
            .where(ResearchRun.customer_id.in_(ids))
            .ext(distinct_on(ResearchRun.customer_id))
            .order_by(ResearchRun.customer_id, ResearchRun.created_at.desc())
        )
    }
    latest_reports: dict[uuid.UUID, Report] = {
        report.customer_id: report
        for report in db.scalars(
            select(Report)
            .where(Report.customer_id.in_(ids))
            .ext(distinct_on(Report.customer_id))
            .order_by(Report.customer_id, Report.version.desc())
        )
    }
    claim_counts: dict[uuid.UUID, dict[str, int]] = {}
    for run_id, status, n in db.execute(
        select(Claim.run_id, Claim.status, func.count())
        .where(
            Claim.run_id.in_([r.id for r in latest_runs.values()]),
            Claim.field != ERP_FIELD,  # found online
        )
        .group_by(Claim.run_id, Claim.status)
    ).all():
        claim_counts.setdefault(run_id, {})[status] = n
    tops: dict[uuid.UUID, Opportunity] = {
        o.report_id: o
        for o in db.scalars(
            select(Opportunity).where(
                Opportunity.report_id.in_([r.id for r in latest_reports.values()]),
                Opportunity.rank == 1,
            )
        )
    }
    accepted: dict[uuid.UUID, list[str]] = {}
    for customer_id, url in db.execute(
        select(SocialAccount.customer_id, SocialAccount.url).where(
            SocialAccount.customer_id.in_(ids), SocialAccount.status == "accepted"
        )
    ).all():
        accepted.setdefault(customer_id, []).append(url)
    rows: list[list[Any]] = []
    for c in customers:
        run = latest_runs.get(c.id)
        report = latest_reports.get(c.id)
        counts = claim_counts.get(run.id, {}) if run is not None else {}
        top = tops.get(report.id) if report is not None else None
        profiles = accepted.get(c.id, [])
        opener = as_dict(as_dict(report.pitch).get("opener")).get("text") if report else None
        rows.append(
            [
                c.source_row, c.external_ref, c.company_name, c.city, c.country, c.quality_score,
                c.resolved_website or c.website_url, c.website_status, " ".join(profiles),
                run.status if run else "not researched", counts.get("verified", 0),
                counts.get("inferred", 0), top.title if top else None,
                top.product_ref if top else None, opener,
                "; ".join(run.gaps.get("items", [])) if run else None,
                f"{base_url}/customers/{c.id}/report" if report else None,
            ]
        )  # fmt: skip
    return rows


def to_csv(header: list[str], rows: list[list[Any]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if v is None else cell(v) for v in row])
    return ("﻿" + buffer.getvalue()).encode("utf-8")  # BOM: Excel opens UTF-8 correctly


def to_xlsx(header: list[str], rows: list[list[Any]], title: str) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:  # pragma: no cover - a new workbook always has one sheet
        raise RuntimeError("no worksheet")
    sheet.title = title[:31]
    sheet.append(header)
    for c in sheet[1]:
        c.font = Font(bold=True)
    for row in rows:
        sheet.append([cell(v) for v in row])
    sheet.freeze_panes = "A2"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


AUDIT_COLUMNS = [
    "claim_id", "company", "status", "basis", "claim", "quote_or_image", "source", "source_date",
    "material_claim_correct (Y/N)", "citation_supports_claim (Y/N)", "notes",
]  # fmt: skip


def audit_sample(db: Session, n: int, seed: int | None = None) -> list[list[Any]]:
    """PRD accuracy gate: a random sample of verified/inferred claims from latest reports,
    with their evidence, for a human to mark correct and supported."""
    latest = (
        select(Report.customer_id, func.max(Report.version).label("v"))
        .group_by(Report.customer_id)
        .subquery()
    )
    run_ids = db.scalars(
        select(Report.run_id).join(
            latest, (Report.customer_id == latest.c.customer_id) & (Report.version == latest.c.v)
        )
    ).all()
    claims = db.execute(
        select(Claim, Customer.company_name)
        .join(Customer, Customer.id == Claim.customer_id)
        .where(
            Claim.run_id.in_(run_ids),
            Claim.status.in_(("verified", "inferred")),
            Claim.field != ERP_FIELD,  # the seller's own records are not research to audit
        )
    ).all()
    picked = random.Random(seed).sample(list(claims), min(n, len(claims)))  # noqa: S311
    rows: list[list[Any]] = []
    for claim, company in picked:
        ev = db.scalar(select(Evidence).where(Evidence.claim_id == claim.id).limit(1))
        source, date = None, None
        if ev is not None and ev.page_id:
            page = db.get(Source, ev.page_id)
            source, date = (page.final_url, page.fetched_at) if page else (None, None)
        elif ev is not None and ev.post_id:
            post = db.get(SocialPost, ev.post_id)
            source, date = (post.permalink, post.posted_at) if post else (None, None)
        rows.append(
            [str(claim.id), company, claim.status, claim.basis, claim.text,
             (ev.quote or ev.image_description) if ev else None, source,
             date.date().isoformat() if date else None, "", "", ""]
        )  # fmt: skip
    return rows
