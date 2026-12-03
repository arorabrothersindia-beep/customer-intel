"""Reuse earlier model work when its inputs have not changed.

Analysis: the documents sent to the model, the prompt versions and the models are hashed; a
customer whose pages and posts are unchanged gets the earlier run's claims and evidence copied
instead of paying for extraction and verification again.

Pitch: the facts (by content), the product profile, the account guidance, the prompt version
and the model settings are hashed; when an earlier report was written from exactly those, its
summary, opportunities and pitch are copied, re-pointed at this run's copies of the facts.
"""

import hashlib
import json
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Claim, Evidence, Opportunity, OpportunityClaim, Report, ResearchRun

ERP_FIELD = "erp"  # the record's own facts are rewritten by the report step every time

ClaimKey = tuple[str, str, str]  # (field, status, text)
MIN_REUSABLE_POINTS = 3


def _digest(parts: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def claim_key(claim: Claim) -> ClaimKey:
    return (claim.field, claim.status, claim.text)


# --- analysis ------------------------------------------------------------------------------


def analysis_fingerprint(rendered: str, image_urls: list[str], settings: Settings) -> str:
    from app.research import prompts  # local: prompts is light, but keeps this module standalone

    return _digest({
        "docs": hashlib.sha256(rendered.encode()).hexdigest(),
        "images": sorted(image_urls),
        "versions": [prompts.EXTRACT_VERSION, prompts.VERIFY_VERSION, prompts.IMAGES_VERSION],
        "models": [settings.llm_route(t).model for t in ("extract", "verify", "images")],
    })  # fmt: skip


def reusable_analysis(db: Session, customer_id: uuid.UUID, fingerprint: str) -> ResearchRun | None:
    """The newest run of this customer whose complete analysis had this fingerprint."""
    for run in db.scalars(
        select(ResearchRun)
        .where(ResearchRun.customer_id == customer_id, ResearchRun.analysis.is_not(None))
        .order_by(ResearchRun.created_at.desc())
        .limit(10)
    ):
        analysis: dict[str, Any] = run.analysis or {}
        if analysis.get("fingerprint") == fingerprint and analysis.get("complete"):
            return run
    return None


def copy_claims(db: Session, source: ResearchRun, target: ResearchRun) -> int:
    """Copy the source run's claims (not the record's own facts) and their evidence."""
    claims = db.scalars(
        select(Claim).where(Claim.run_id == source.id, Claim.field != ERP_FIELD)
    ).all()
    evidence = db.scalars(
        select(Evidence).where(Evidence.claim_id.in_([c.id for c in claims]))
    ).all()
    by_claim: dict[uuid.UUID, list[Evidence]] = {}
    for row in evidence:
        by_claim.setdefault(row.claim_id, []).append(row)
    for old in claims:
        new = Claim(
            tenant_id=old.tenant_id, run_id=target.id, customer_id=old.customer_id,
            field=old.field, text=old.text, status=old.status, basis=old.basis,
            reasoning=old.reasoning, self_reported=old.self_reported,
            observed_at=old.observed_at, stale=old.stale,
        )  # fmt: skip
        db.add(new)
        db.flush()
        db.add_all(
            Evidence(
                tenant_id=e.tenant_id,
                claim_id=new.id,
                source_type=e.source_type,
                page_id=e.page_id,
                post_id=e.post_id,
                quote=e.quote,
                quote_found=e.quote_found,
                image_description=e.image_description,
                accessed_at=e.accessed_at,
            )
            for e in by_claim.get(old.id, [])
        )
    return len(claims)


# --- pitch ---------------------------------------------------------------------------------


def pitch_fingerprint(
    claims: list[Claim], profile_id: uuid.UUID, guidance: str, version: str, settings: Settings
) -> str:
    route = settings.llm_route("pitch")
    return _digest({
        "claims": sorted(claim_key(c) for c in claims),
        "profile": str(profile_id),
        "guidance": guidance,
        "version": version,
        "route": [route.model, route.effort, route.max_tokens],
    })  # fmt: skip


def reuse_pitch(
    db: Session,
    report: Report,
    claims: list[Claim],
    fingerprint: str,
    before_write: Callable[[], None] | None = None,
) -> bool:
    """Fill `report` from the newest earlier report written from the same inputs. False (and
    nothing changed) when there is none, or its facts can no longer be matched. Only reads
    until a match is found; `before_write` then runs first (it saves the report itself)."""
    earlier = next(
        (
            r
            for r in db.scalars(
                select(Report)
                .where(Report.customer_id == report.customer_id, Report.id != report.id)
                .order_by(Report.version.desc())
                .limit(10)
            )
            if (r.pitch or {}).get("fingerprint") == fingerprint
            # an incomplete pitch (no talking points) is never worth copying
            and len((r.pitch or {}).get("talking_points") or []) >= MIN_REUSABLE_POINTS
        ),
        None,
    )
    if earlier is None or earlier.pitch is None:
        return False
    pitch: dict[str, Any] = dict(earlier.pitch)
    old_ids: dict[str, str] = dict(pitch.get("claim_ids") or {})
    keys: dict[str, list[str]] = dict(pitch.get("claim_keys") or {})
    now_by_key = {claim_key(c): c for c in claims}
    remap: dict[str, uuid.UUID] = {}
    for label, old_id in old_ids.items():
        key = keys.get(label)
        new = now_by_key.get((key[0], key[1], key[2])) if key and len(key) == 3 else None
        if new is None:
            return False  # a fact it cites is gone or changed: write a fresh pitch
        remap[old_id] = new.id
        old_ids[label] = str(new.id)
    pitch["claim_ids"] = old_ids
    if before_write is not None:
        before_write()
    report.summary = earlier.summary
    report.summary_claims = list(earlier.summary_claims)
    report.pitch = pitch
    report.dropped = {**earlier.dropped, "reused_from_version": earlier.version}
    for opp in db.scalars(select(Opportunity).where(Opportunity.report_id == earlier.id)):
        copy = Opportunity(
            tenant_id=opp.tenant_id, report_id=report.id, rank=opp.rank,
            product_ref=opp.product_ref, title=opp.title, rationale=opp.rationale,
            inferred=opp.inferred,
        )  # fmt: skip
        db.add(copy)
        db.flush()
        links = db.scalars(
            select(OpportunityClaim.claim_id).where(OpportunityClaim.opportunity_id == opp.id)
        )
        db.add_all(
            OpportunityClaim(tenant_id=opp.tenant_id, opportunity_id=copy.id,
                             claim_id=remap[str(c)])
            for c in links
            if str(c) in remap
        )  # fmt: skip
    return True


def last_brief_run(db: Session, customer_id: uuid.UUID) -> ResearchRun | None:
    """The research behind this customer's latest written sales brief."""
    for report in db.scalars(
        select(Report).where(Report.customer_id == customer_id).order_by(Report.version.desc())
    ):
        if report.pitch:
            return db.get(ResearchRun, report.run_id)
    return None


def has_brief(db: Session, customer_id: uuid.UUID) -> bool:
    """A sales brief was written for this customer before: a failing AI service must not take
    its place (D123)."""
    return last_brief_run(db, customer_id) is not None
