"""Everything a report shows, assembled once for the web page, PDF and DOCX (FR-17).

Claims become numbered footnotes, in order of first citation; every number links to the
claim's evidence (quote or image description, source link, date).
"""

import datetime as dt
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Claim,
    Customer,
    DataQualityIssue,
    Evidence,
    Opportunity,
    OpportunityClaim,
    ProductProfile,
    Report,
    ResearchRun,
    SocialAccount,
    SocialPost,
    Source,
)
from app.social.urls import platform_name

FIELD_LABELS = {
    "business_model": "Business type",
    "product": "Products",
    "service": "Services",
    "target_market": "Target markets",
    "activity": "Recent activity",
    "location": "Locations",
    "positioning": "Positioning",
    "content_theme": "Content themes",
    "certification": "Certifications",
    "channel": "Sales channels",
    "brand": "Brands",
    "price": "Prices",
    "sourcing": "Diamond sourcing",
    "reputation": "What customers say",
    "b2b_terms": "Trade terms",
    "signal": "Buying signals",
    "erp": "Our records",
    "other": "Other",
}


@dataclass
class EvidenceView:
    kind: str  # page | post | erp
    url: str | None
    label: str
    quote: str | None
    image_description: str | None
    date: dt.datetime | None
    quote_found: bool


@dataclass
class ClaimView:
    number: int
    id: uuid.UUID
    field: str
    text: str
    status: str
    basis: str
    stale: bool
    observed_at: dt.datetime | None
    evidence: list[EvidenceView]


@dataclass
class CitedView:
    text: str
    refs: list[int]
    # Rests on their own website or posts, not only on our records (D113): a line that does
    # not is shown as general, so a rep knows to make it personal.
    own: bool = True


@dataclass
class OpportunityView:
    rank: int
    product_ref: str
    product_name: str
    title: str
    rationale: str
    inferred: bool
    refs: list[int]


@dataclass
class ReportView:
    customer: Customer
    report: Report
    run: ResearchRun
    profile_version: int | None
    summary: CitedView | None
    opportunities: list[OpportunityView]
    opener: CitedView | None
    talking_points: list[CitedView]
    objections: list[dict[str, Any]]
    claims_by_field: dict[str, list[ClaimView]]
    unverified: list[ClaimView]
    accounts: list[SocialAccount]
    stats: dict[str, Any]
    gaps: list[str]
    issues: list[DataQualityIssue]
    dropped: dict[str, Any] = field(default_factory=dict[str, Any])
    personal_points: list[CitedView] = field(default_factory=list[CitedView])
    call_script: list[CitedView] = field(default_factory=list[CitedView])
    # The call plan around the pitch (D101); empty on reports written before it.
    objective: CitedView | None = None
    gatekeeper: list[CitedView] = field(default_factory=list[CitedView])
    discovery_questions: list[CitedView] = field(default_factory=list[CitedView])
    value_proposition: CitedView | None = None
    advantages: list[CitedView] = field(default_factory=list[CitedView])
    qualification_questions: list[CitedView] = field(default_factory=list[CitedView])
    close: CitedView | None = None
    next_step: str | None = None  # "meeting", "quotation", ... (generate.NEXT_STEPS)
    email_subject: str = ""
    email: CitedView | None = None
    whatsapp: CitedView | None = None
    next_call: str = ""
    # Business potential (D112); None on reports written before it.
    assessment: dict[str, Any] | None = None
    # Likely needs, each with the question that confirms it (D113), and what each numbered
    # fact says, so a line can show the fact it rests on.
    likely_needs: list[dict[str, CitedView]] = field(default_factory=list[dict[str, CitedView]])
    facts: dict[int, str] = field(default_factory=dict[int, str])

    def because(self, item: "CitedView | None") -> str | None:
        """The first fact a line rests on, for "Because: ..." under a question."""
        if item is None:
            return None
        for n in item.refs:
            if n in self.facts:
                return self.facts[n]
        return None

    @property
    def personal(self) -> tuple[int, int]:
        """(lines resting on their own website or posts, spoken lines in all)."""
        lines = [x for x in (self.opener, self.value_proposition, self.close) if x]
        lines += [*self.talking_points, *self.personal_points, *self.call_script,
                  *self.discovery_questions]  # fmt: skip
        return sum(1 for x in lines if x.own), len(lines)

    @property
    def has_plan(self) -> bool:
        """Written with the call plan (D101); older reports have the pitch parts only."""
        return bool((self.report.pitch or {}).get("plan"))

    @property
    def erp_only(self) -> bool:
        """Nothing usable was found online: the brief rests on the customer record alone."""
        pitch: dict[str, Any] = self.report.pitch or {}
        return pitch.get("basis") == "erp_only"

    @property
    def claim_count(self) -> int:
        return sum(len(v) for v in self.claims_by_field.values())


def latest_report(db: Session, customer_id: uuid.UUID) -> Report | None:
    return db.scalar(
        select(Report)
        .where(Report.customer_id == customer_id)
        .order_by(Report.version.desc())
        .limit(1)
    )


def build_view(db: Session, customer: Customer, report: Report) -> ReportView:
    run = db.get(ResearchRun, report.run_id)
    if run is None:  # cannot happen: the report is cascade-deleted with its run
        raise LookupError("Report has no research run")
    claims = db.scalars(select(Claim).where(Claim.run_id == run.id)).all()
    by_uuid = {str(c.id): c for c in claims}
    evidence = evidence_for(db, [c.id for c in claims])

    numbers: dict[str, int] = {}

    def ref(claim_uuid: str) -> int | None:
        if claim_uuid not in by_uuid:
            return None
        if claim_uuid not in numbers:
            numbers[claim_uuid] = len(numbers) + 1
        return numbers[claim_uuid]

    pitch: dict[str, Any] = report.pitch or {}
    c_map: dict[str, str] = pitch.get("claim_ids", {})

    field_of = {str(c.id): c.field for c in claims}

    def cited(item: dict[str, Any] | None) -> CitedView | None:
        if not item:
            return None
        cids: list[str] = item.get("claims", [])
        refs = [r for cid in cids if (r := ref(c_map.get(cid, ""))) is not None]
        own = any(field_of.get(c_map.get(cid, ""), "erp") != "erp" for cid in cids)
        return CitedView(str(item["text"]), refs, own)

    summary = None
    if report.summary:
        summary = cited({"text": report.summary, "claims": report.summary_claims})
    profile = (
        db.get(ProductProfile, report.product_profile_id) if report.product_profile_id else None
    )
    names = {str(p["ref"]).upper(): str(p["name"]) for p in (profile.products if profile else [])}
    opportunities: list[OpportunityView] = []
    for opp in db.scalars(
        select(Opportunity).where(Opportunity.report_id == report.id).order_by(Opportunity.rank)
    ):
        claim_ids = db.scalars(
            select(OpportunityClaim.claim_id).where(OpportunityClaim.opportunity_id == opp.id)
        ).all()
        refs = [r for c in claim_ids if (r := ref(str(c))) is not None]
        opportunities.append(
            OpportunityView(opp.rank, opp.product_ref, names.get(opp.product_ref, opp.product_ref),
                            opp.title, opp.rationale, opp.inferred, sorted(refs))
        )  # fmt: skip
    opener = cited(pitch.get("opener"))
    points = [p for p in (cited(i) for i in pitch.get("talking_points", [])) if p]
    personal = [p for p in (cited(i) for i in pitch.get("personal_points", [])) if p]
    script = [p for p in (cited(i) for i in pitch.get("call_script", [])) if p]

    def many(key: str) -> list[CitedView]:
        items: list[dict[str, Any]] = pitch.get(key) or []
        return [p for p in (cited(i) for i in items) if p]

    follow: dict[str, Any] = pitch.get("follow_up") or {}
    close_item: dict[str, Any] | None = pitch.get("close")
    objections: list[dict[str, Any]] = []
    for o in pitch.get("objections", []):
        cids: list[str] = o.get("claims", [])
        refs = [r for cid in cids if (r := ref(c_map.get(cid, ""))) is not None]
        objections.append({**o, "refs": refs})

    raw: dict[str, Any] = pitch.get("assessment") or {}
    assessed: dict[str, Any] | None = None
    if raw:

        def all_cited(items: list[dict[str, Any]]) -> list[CitedView]:
            return [p for p in (cited(i) for i in items) if p]

        offers: list[dict[str, Any]] = raw.get("offers") or []
        findings: list[dict[str, Any]] = raw.get("findings") or []
        assessed = {
            **{k: raw.get(k) for k in ("potential", "priority", "capacity", "repeat_level",
                                       "partnership_level", "notes")},
            "potential_reason": cited(raw.get("potential_reason")),
            "priority_reason": cited(raw.get("priority_reason")),
            "capacity_reason": cited(raw.get("capacity_reason")),
            "offers": [{"ref": o["ref"], "name": names.get(o["ref"], o["ref"]),
                        "reason": cited(o.get("reason"))} for o in offers],
            "immediate": all_cited(raw.get("immediate") or []),
            "findings": [{**f, "points": all_cited(f.get("points") or [])} for f in findings],
        }  # fmt: skip

    needs_raw: list[dict[str, Any]] = pitch.get("likely_needs") or []
    likely_needs: list[dict[str, CitedView]] = []
    for item in needs_raw:
        need, question = cited(item.get("need")), cited(item.get("question"))
        if need and question:
            likely_needs.append({"need": need, "question": question})

    # Remaining usable claims get numbers after the cited ones, verified first.
    ordered = sorted(
        (c for c in claims if c.status != "unverified"),
        key=lambda c: (c.status != "verified", c.field, c.text),
    )
    for claim in ordered:
        ref(str(claim.id))
    by_field: dict[str, list[ClaimView]] = {}
    for claim in sorted(ordered, key=lambda c: numbers[str(c.id)]):
        view = _claim_view(claim, numbers[str(claim.id)], evidence.get(claim.id, []))
        by_field.setdefault(FIELD_LABELS.get(claim.field, claim.field), []).append(view)
    # Topics in a fixed reading order (products first), not in the order facts were numbered.
    rank = {label: i for i, label in enumerate(FIELD_LABELS.values())}
    by_field = dict(sorted(by_field.items(), key=lambda kv: rank.get(kv[0], len(rank))))
    unverified = [
        _claim_view(c, 0, evidence.get(c.id, [])) for c in claims if c.status == "unverified"
    ]
    accounts = db.scalars(
        select(SocialAccount)
        .where(SocialAccount.customer_id == customer.id, SocialAccount.status == "accepted")
        .order_by(SocialAccount.platform)
    ).all()
    issues = db.scalars(
        select(DataQualityIssue).where(
            DataQualityIssue.customer_id == customer.id,
            DataQualityIssue.resolved.is_(False),
            DataQualityIssue.severity != "info",
        )
    ).all()
    return ReportView(
        customer=customer,
        report=report,
        run=run,
        profile_version=profile.version if profile else None,
        summary=summary,
        opportunities=opportunities,
        opener=opener,
        talking_points=points,
        objections=objections,
        claims_by_field=by_field,
        unverified=unverified,
        accounts=list(accounts),
        stats=(run.analysis or {}).get("platforms", {}),
        gaps=list(run.gaps.get("items", [])),
        issues=list(issues),
        dropped=report.dropped,
        personal_points=personal,
        call_script=script,
        objective=cited(pitch.get("objective")),
        gatekeeper=many("gatekeeper"),
        discovery_questions=many("discovery_questions"),
        value_proposition=cited(pitch.get("value_proposition")),
        advantages=many("advantages"),
        qualification_questions=many("qualification_questions"),
        close=cited(close_item),
        next_step=(close_item or {}).get("next_step"),
        email_subject=str(follow.get("email_subject") or ""),
        email=cited(follow.get("email")),
        whatsapp=cited(follow.get("whatsapp")),
        next_call=str(follow.get("next_call") or ""),
        assessment=assessed,
        likely_needs=likely_needs,
        facts={n: by_uuid[u].text for u, n in numbers.items() if u in by_uuid},
    )


def _claim_view(claim: Claim, number: int, evidence: list[EvidenceView]) -> ClaimView:
    return ClaimView(
        number=number,
        id=claim.id,
        field=claim.field,
        text=claim.text,
        status=claim.status,
        basis=claim.basis,
        stale=claim.stale,
        observed_at=claim.observed_at,
        evidence=evidence,
    )


def evidence_for(db: Session, claim_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[EvidenceView]]:
    if not claim_ids:
        return {}
    rows = db.scalars(select(Evidence).where(Evidence.claim_id.in_(claim_ids))).all()
    pages = {
        s.id: s
        for s in db.scalars(
            select(Source).where(Source.id.in_([r.page_id for r in rows if r.page_id]))
        )
    }
    posts = {
        p.id: (p, platform)
        for p, platform in db.execute(
            select(SocialPost, SocialAccount.platform)
            .join(SocialAccount, SocialAccount.id == SocialPost.account_id)
            .where(SocialPost.id.in_([r.post_id for r in rows if r.post_id]))
        ).all()
    }
    result: dict[uuid.UUID, list[EvidenceView]] = {}
    for row in rows:
        if row.page_id and row.page_id in pages:
            page = pages[row.page_id]
            view = EvidenceView("page", page.final_url, page.title or page.final_url, row.quote,
                                None, page.fetched_at, row.quote_found)  # fmt: skip
        elif row.post_id and row.post_id in posts:
            post, platform = posts[row.post_id]
            removed = post.removed_at is not None
            view = EvidenceView(
                "post",
                None if removed else post.permalink,
                f"{platform_name(platform)} post, {post.posted_at:%d %b %Y}"
                + (" (since removed)" if removed else ""),
                row.quote,
                row.image_description,
                post.posted_at,
                row.quote_found,
            )
        elif row.source_type == "erp":
            view = EvidenceView("erp", None, "Our customer record (uploaded file)", row.quote,
                                None, row.accessed_at, row.quote_found)  # fmt: skip
        else:
            continue
        result.setdefault(row.claim_id, []).append(view)
    return result


@dataclass
class Neighbours:
    """Where a customer sits among the reported customers of its list (best fit first), for
    Previous / Next and the queue beside a briefing."""

    previous: uuid.UUID | None
    next: uuid.UUID | None
    position: int
    total: int
    rail: list[Customer] = field(default_factory=list[Customer])


RAIL_SIZE = 12


def report_neighbours(db: Session, customer: Customer) -> Neighbours:
    reported = select(Report.customer_id).distinct().scalar_subquery()
    ranked = list(
        db.scalars(
            select(Customer)
            .where(
                Customer.batch_id == customer.batch_id,
                Customer.status != "merged",
                Customer.id.in_(reported),
            )
            .order_by(
                Customer.priority_score.desc().nulls_last(),
                func.lower(Customer.company_name),
                Customer.source_row,
            )
        )
    )
    ids = [c.id for c in ranked]
    if customer.id not in ids:
        return Neighbours(None, None, 0, len(ids), ranked[:RAIL_SIZE])
    at = ids.index(customer.id)
    start = min(max(at - RAIL_SIZE // 2, 0), max(len(ranked) - RAIL_SIZE, 0))
    return Neighbours(
        ids[at - 1] if at > 0 else None,
        ids[at + 1] if at + 1 < len(ids) else None,
        at + 1,
        len(ids),
        ranked[start : start + RAIL_SIZE],
    )


def latest_post(db: Session, customer_id: uuid.UUID) -> tuple[SocialPost, str] | None:
    """The newest public post still online from an accepted profile: (post, platform)."""
    row = db.execute(
        select(SocialPost, SocialAccount.platform)
        .join(SocialAccount, SocialAccount.id == SocialPost.account_id)
        .where(
            SocialAccount.customer_id == customer_id,
            SocialAccount.status == "accepted",
            SocialPost.removed_at.is_(None),
            SocialPost.caption_excerpt.is_not(None),
        )
        .order_by(SocialPost.posted_at.desc())
        .limit(1)
    ).first()
    return (row[0], row[1]) if row else None


def report_versions(db: Session, customer_id: uuid.UUID) -> list[Report]:
    """Every version of a customer's report, newest first."""
    return list(
        db.scalars(
            select(Report).where(Report.customer_id == customer_id).order_by(Report.version.desc())
        )
    )


def what_changed(before: ReportView, after: ReportView) -> list[str]:
    """Plain-English differences between two versions of a report, for the version picker."""
    changes: list[str] = []
    if before.profile_version != after.profile_version and after.profile_version:
        was = f" (was version {before.profile_version})" if before.profile_version else ""
        changes.append(f"Uses products version {after.profile_version}{was}")
    old_opps = {o.title for o in before.opportunities}
    new_opps = {o.title for o in after.opportunities}
    changes += [f"New opportunity: {t}" for t in sorted(new_opps - old_opps)]
    changes += [f"Dropped opportunity: {t}" for t in sorted(old_opps - new_opps)]
    if (before.opener and before.opener.text) != (after.opener and after.opener.text):
        changes.append("New opener" if after.opener else "No opener any more")
    old_points = {p.text for p in before.talking_points}
    new_points = {p.text for p in after.talking_points}
    added, removed = len(new_points - old_points), len(old_points - new_points)
    if added or removed:
        changes.append(f"Talking points: {added} new, {removed} dropped")
    if before.run.id != after.run.id:
        diff = after.claim_count - before.claim_count
        changes.append(
            "Researched again: " + (f"{diff:+d} facts" if diff else "same number of facts")
        )
    return changes or ["Same content, written again"]
