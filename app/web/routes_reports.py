import datetime as dt
import re
import uuid
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app import audit, calls
from app.admin import settings as tenant_settings
from app.auth.service import AuthContext
from app.intake.normalize import is_listing_host
from app.models import CallLog, Customer, Feedback, ProductProfile, ResearchRun, SocialAccount
from app.pii.vault import Contact, read_contact
from app.reports.assessment import estimate
from app.reports.exports import (
    AUDIT_COLUMNS,
    PdfUnavailableError,
    audit_sample,
    render_docx,
    render_pdf,
    to_csv,
)
from app.reports.prep import before_you_call
from app.reports.profile import latest_profile
from app.reports.quick import quick
from app.reports.view import (
    ReportView,
    build_view,
    latest_report,
    report_neighbours,
    report_versions,
    what_changed,
)
from app.research import changes as rules
from app.research import highlights
from app.research.company_profile import build_profile
from app.research.jewelry import BUSINESS_KINDS, TRADE_TOPICS, openings, trade_topics
from app.research.listings import directory_listings
from app.research.places import google_profile
from app.research.queue import regenerate_report, research_busy
from app.research.snapshots import logo_data_uri
from app.research.social_signals import social_signals
from app.social.review import undecided
from app.web import history
from app.web.deps import (
    Auth,
    Cipher,
    Csrf,
    Db,
    client_ip,
    render,
    require_role,
    safe_next,
    templates,
    with_done,
)
from app.web.routes_find import progress_page

router = APIRouter()
Admin = Annotated[AuthContext, Depends(require_role("admin"))]

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _customer(db: Db, customer_id: uuid.UUID) -> Customer:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    return customer


OPTED_OUT = "This customer opted out: contact details and calls are off."


def _contactable(customer: Customer) -> Customer:
    """FR-24: an opted-out customer is never called, so their contact is never shown for a call
    and no call is logged. Erasure and the access export (Privacy) are separate and still work."""
    if customer.suppressed:
        raise HTTPException(status_code=403, detail=OPTED_OUT)
    return customer


Version = Annotated[int | None, Query(ge=1)]


def _view(db: Db, customer: Customer, version: int | None = None):
    if version is None:
        report = latest_report(db, customer.id)
    else:
        report = next((r for r in report_versions(db, customer.id) if r.version == version), None)
    if report is None:
        raise HTTPException(status_code=404, detail="No report yet for this customer")
    return build_view(db, customer, report)


def _file(content: bytes, media_type: str, name: str) -> Response:
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def _slug(customer: Customer) -> str:
    base = "".join(ch if ch.isalnum() else "-" for ch in (customer.company_name or "customer"))
    return "-".join(filter(None, base.lower().split("-")))[:60] or "customer"


def _report_page(
    request: Request,
    db: Db,
    ctx: AuthContext,
    customer: Customer,
    contact: Contact | None,
    version: int | None = None,
    call_error: str | None = None,
    call_form: dict[str, str] | None = None,
) -> Response:
    view = _view(db, customer, version)
    versions = report_versions(db, customer.id)
    earlier = next((r for r in versions if r.version < view.report.version), None)
    products = latest_profile(db)
    response = render(
        request, "report.html", ctx, v=view, contact=contact,
        around=report_neighbours(db, customer),
        versions=versions, latest_version=versions[0].version,
        changes=what_changed(build_view(db, customer, earlier), view) if earlier else [],
        earlier_version=earlier.version if earlier else None,
        products_now=products.version if products else None,
        flags=_profile_flags(db, customer.id),
        calls=(history := calls.history(db, customer.id)),
        callers=calls.caller_names(db, history),
        outcomes=calls.OUTCOMES,
        today=(day := calls.today()), presets=calls.follow_up_presets(day),
        call_error=call_error, call_form=call_form or {},
        trade=(trade := trade_card(db, customer, view.run.id, social=True)),
        prep=before_you_call(view, trade, customer),
        quick=quick(view, trade, contact=contact),
        **_research_context(db, customer, view, trade),
    )  # fmt: skip
    if call_error:
        response.status_code = 400
    return response


def _research_context(
    db: Db, customer: Customer, view: ReportView, trade: dict[str, object]
) -> dict[str, object]:
    """The company header and Research History (D117): their logo, current research status and
    every earlier pass."""
    latest = history.latest_snapshot(db, customer)
    run = history.latest_run(db, customer)
    return {
        "logo": logo_data_uri(latest.logo_png) if latest else None,
        "stale_labels": [
            rules.FIELDS[f][0] for f in (latest.stale_fields if latest else []) if f in rules.FIELDS
        ],
        "passes": history.customer_passes(db, customer),
        "names": history.user_names(db, customer.tenant_id),
        "run_status": run.status if run else None,
        "unsure": sum(len(a) for a in undecided(db, customer).values()),
        "busy": run is not None and run.status in ("queued", "running"),
        "researched_at": history.last_success(db, customer),
        "verify": history.to_verify(view, trade),
    }


def trade_card(
    db: Db, customer: Customer, run_id: uuid.UUID | None, *, social: bool = False
) -> dict[str, object]:
    """The company profile card (D74): their own confirmed website (a social page or directory
    listing confirmed before D73 does not count), and trade chips, store count and price tier
    from this run's checked facts."""
    site = customer.resolved_website if customer.website_status == "confirmed" else None
    if site and is_listing_host(urlsplit(site).hostname):
        site = None
    jewelry = build_profile(db, customer, run_id, contact=False).jewelry if run_id else None
    # What their posts show (D109), on the report page and in chat only: the side sheet and
    # lists do not need the extra reads.
    signals = (
        social_signals(db, customer.id, run_id, jewelry, dt.datetime.now(dt.UTC).date())
        if social
        else None
    )
    # The money estimate (D112), from the tenant's own order values: on the report and in
    # chat, worked out when shown so a change in Settings applies at once.
    money = None
    if social:
        chosen = tenant_settings.for_tenant(db, customer.tenant_id)
        values = {k: v.model_dump() for k, v in chosen.order_values.items()}
        money = estimate(values, chosen.order_currency, jewelry, customer.segment_kind)
    seen = highlights.stored(db, customer) if social else []  # D125: new and attractive
    profile = latest_profile(db) if social else None
    ours = strengths(profile)  # D129
    listed = directory_listings(db, customer.id) if social else []  # D143
    names = [str(p.get("name") or "") for p in (profile.products if profile else [])]  # D130
    if jewelry is None:
        return {"site": site, "labels": [], "stores": None, "price_tier": None, "kinds": [],
                "openings": [], "social": signals, "estimate": money,
                "highlights": seen, "strengths": ours, "products": names,
                "listings": listed}  # fmt: skip
    return {
        "social": signals,
        "highlights": seen,
        "strengths": ours,
        "products": names,
        "estimate": money,
        "google": google_profile(db, customer.id) if social else None,  # D114
        "listings": listed,  # Yelp and Manta (D143)
        "site": site,
        "labels": [TRADE_TOPICS[key] for key in trade_topics(jewelry)],
        "stores": jewelry.store_count[0].value if jewelry.store_count else None,
        "price_tier": jewelry.price_tier,
        "kinds": [BUSINESS_KINDS[key] for key in jewelry.kinds],
        # What their offer suggests they need (D108), each with the quote it rests on.
        "openings": [
            {
                "title": o.title,
                "need": o.need,
                "quote": o.evidence[0].snippet,
                "url": o.evidence[0].source_url,
                "inferred": o.evidence[0].status == "inferred",
            }
            for o in openings(jewelry)
        ],
    }


def strengths(profile: ProductProfile | None) -> list[str]:
    """Why customers buy from us, one line each, from the product profile."""
    lines = (profile.proof_points if profile else "").splitlines()
    found = (re.sub(r"^\s*(?:\d+[.)]|[-*•])\s*", "", x).strip() for x in lines)
    return [x for x in found if len(x) >= 12]


@router.get("/customers/{customer_id}/preview")
def customer_preview(request: Request, db: Db, ctx: Auth, customer_id: uuid.UUID) -> Response:
    """The side sheet a table row opens (D77): fit and its reasons, the summary, website, trade,
    profiles and the last call, with a button to the briefing. A fragment, not a page;
    company-level details only."""
    customer = _customer(db, customer_id)
    report = latest_report(db, customer.id)
    run = db.scalar(
        select(ResearchRun)
        .where(ResearchRun.customer_id == customer.id)
        .order_by(ResearchRun.created_at.desc())
        .limit(1)
    )
    accounts = db.scalars(
        select(SocialAccount)
        .where(SocialAccount.customer_id == customer.id, SocialAccount.status == "accepted")
        .order_by(SocialAccount.platform)
    ).all()
    last = calls.history(db, customer.id, limit=1)
    return render(
        request, "_customer_preview.html", ctx, customer=customer, report=report, run=run,
        summary=report.summary if report else None,
        parts=(customer.priority_parts or {}).get("parts", [])[:4],
        trade=trade_card(db, customer, report.run_id if report else None),
        accounts=accounts, last_call=last[0] if last else None, outcomes=calls.OUTCOMES,
    )  # fmt: skip


def _profile_flags(db: Db, customer_id: uuid.UUID) -> dict[uuid.UUID, Feedback]:
    """Open "wrong profile" flags on this customer's profiles, by profile."""
    return {
        f.account_id: f
        for f in db.scalars(
            select(Feedback).where(
                Feedback.customer_id == customer_id,
                Feedback.verdict == "wrong_profile",
                Feedback.account_id.is_not(None),
            )
        )
        if f.account_id is not None
    }


@router.post("/customers/{customer_id}/calls", dependencies=[Csrf])
def log_call(
    request: Request,
    db: Db,
    ctx: Auth,
    customer_id: uuid.UUID,
    outcome: Annotated[str, Form(max_length=20)] = "",
    note: Annotated[str, Form(max_length=2000)] = "",
    follow_up_on: Annotated[str, Form(max_length=10)] = "",
) -> Response:
    """Save a sales note (how a call or contact went), from the profile's Sales Notes tab;
    back there afterwards. Notes stay apart from what research found."""
    customer = _contactable(_customer(db, customer_id))
    try:
        when = dt.date.fromisoformat(follow_up_on) if follow_up_on else None
        call = calls.log_call(
            db, customer=customer, user_id=ctx.user_id, outcome=outcome, note=note,
            follow_up_on=when, ip=client_ip(request),
        )  # fmt: skip
    except ValueError as exc:  # CallLogError, or a malformed date
        db.rollback()
        message = str(exc) if isinstance(exc, calls.CallLogError) else "Enter a valid date"
        form = {"outcome": outcome, "note": note, "follow_up_on": follow_up_on}
        return _report_page(request, db, ctx, customer, None, call_error=message, call_form=form)
    db.commit()
    back = f"/customers/{customer.id}/report#notes"
    return RedirectResponse(
        with_done(back, "call_logged", undo=f"/calls/{call.id}/delete"), status_code=303
    )


@router.post("/calls/{call_id}/delete", dependencies=[Csrf])
def delete_call(
    request: Request,
    db: Db,
    ctx: Auth,
    call_id: uuid.UUID,
    next: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    """Remove a call logged by mistake: whoever logged it, or an admin."""
    call = db.get(CallLog, call_id)
    if call is None:
        raise HTTPException(status_code=404)
    if call.user_id != ctx.user_id and ctx.role != "admin":
        raise HTTPException(status_code=403)
    customer_id = call.customer_id
    db.delete(call)
    audit.record(
        db, tenant_id=ctx.tenant_id, user_id=ctx.user_id, action="call.removed",
        target=str(customer_id), ip=client_ip(request),
    )  # fmt: skip
    db.commit()
    back = safe_next(next, f"/customers/{customer_id}/report#notes")
    return RedirectResponse(with_done(back, "call_removed"), status_code=303)


@router.get("/customers/{customer_id}/report")
def report_page(
    request: Request, db: Db, ctx: Auth, customer_id: uuid.UUID, version: Version = None
) -> Response:
    customer = _customer(db, customer_id)
    if version is None and latest_report(db, customer.id) is None:
        if customer.status == "merged":
            raise HTTPException(status_code=404)
        return progress_page(request, db, ctx, customer)  # no report yet (D121)
    return _report_page(request, db, ctx, customer, None, version)


@router.post("/customers/{customer_id}/contact", dependencies=[Csrf])
def reveal_contact(
    request: Request, db: Db, ctx: Auth, cipher: Cipher, customer_id: uuid.UUID
) -> Response:
    customer = _contactable(_customer(db, customer_id))
    contact = read_contact(
        db, cipher, customer_id=customer.id, viewer_id=ctx.user_id, ip=client_ip(request),
        purpose="report",
    )  # fmt: skip
    db.commit()  # the PII view is audited even if rendering fails later
    return _report_page(request, db, ctx, customer, contact)


@router.get("/customers/{customer_id}/report.pdf")
def report_pdf(
    request: Request, db: Db, ctx: Auth, customer_id: uuid.UUID, version: Version = None
) -> Response:
    customer = _customer(db, customer_id)
    view = _view(db, customer, version)
    html = templates.get_template("report_print.html").render(v=view, printable=True)
    try:
        pdf = render_pdf(html)
    except PdfUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    _audit_export(db, ctx, request, "export.report_pdf", customer.id)
    return _file(pdf, "application/pdf", f"{_slug(customer)}-report-v{view.report.version}.pdf")


@router.get("/customers/{customer_id}/report.docx")
def report_docx(
    request: Request, db: Db, ctx: Auth, customer_id: uuid.UUID, version: Version = None
) -> Response:
    customer = _customer(db, customer_id)
    view = _view(db, customer, version)
    _audit_export(db, ctx, request, "export.report_docx", customer.id)
    return _file(render_docx(view), DOCX, f"{_slug(customer)}-report-v{view.report.version}.docx")


@router.post("/customers/{customer_id}/regenerate", dependencies=[Csrf])
def regenerate(request: Request, db: Db, ctx: Admin, customer_id: uuid.UUID) -> Response:
    customer = _customer(db, customer_id)
    if research_busy(db, customer.id):  # the pass on its way writes a new brief anyway
        return RedirectResponse(
            with_done(f"/customers/{customer.id}/report", "fetch_busy"), status_code=303
        )
    if not regenerate_report(db, customer=customer, user_id=ctx.user_id, ip=client_ip(request)):
        raise HTTPException(status_code=409, detail="Research this customer first")
    db.commit()
    return RedirectResponse(
        f"/customers/{customer.id}/report?done=rewrite_started", status_code=303
    )


@router.get("/admin/audit-sample.csv")
def audit_sample_csv(request: Request, db: Db, ctx: Admin, n: int = 100) -> Response:
    rows = audit_sample(db, max(1, min(n, 500)))
    _audit_export(db, ctx, request, "export.audit_sample", None, {"claims": len(rows)})
    return _file(to_csv(AUDIT_COLUMNS, rows), "text/csv; charset=utf-8", "claim-audit-sample.csv")


def _audit_export(
    db: Db,
    ctx: AuthContext,
    request: Request,
    action: str,
    target: uuid.UUID | None,
    details: dict[str, int] | None = None,
) -> None:
    audit.record(
        db, tenant_id=ctx.tenant_id, user_id=ctx.user_id, action=action,
        target=str(target) if target else None, ip=client_ip(request), details=dict(details or {}),
    )  # fmt: skip
    db.commit()
