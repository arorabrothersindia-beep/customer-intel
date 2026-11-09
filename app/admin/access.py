"""Access export (FR-24 / GDPR, CCPA, DPDP access rights): everything held about one customer,
as JSON. Decrypting the contact fields is a PII view and is audited."""

import json
import uuid
from dataclasses import asdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    CallLog,
    ChatMessage,
    ChatThread,
    Claim,
    Customer,
    DataQualityIssue,
    Evidence,
    Feedback,
    Opportunity,
    Report,
    SocialAccount,
    SocialPost,
    Source,
)
from app.pii.crypto import PiiCipher
from app.pii.vault import read_contact


def export(
    db: Session, cipher: PiiCipher, *, customer: Customer, viewer_id: uuid.UUID, ip: str | None
) -> bytes:
    contact = read_contact(
        db, cipher, customer_id=customer.id, viewer_id=viewer_id, ip=ip, purpose="access_export"
    )
    accounts = db.scalars(
        select(SocialAccount).where(SocialAccount.customer_id == customer.id)
    ).all()
    claims = db.scalars(select(Claim).where(Claim.customer_id == customer.id)).all()
    reports = db.scalars(select(Report).where(Report.customer_id == customer.id)).all()
    data: dict[str, Any] = {
        "customer": _row(
            customer,
            (
                "id",
                "external_ref",
                "kind",
                "company_name",
                "city",
                "country",
                "website_url",
                "resolved_website",
                "business_domain",
                "quality_score",
                "status",
                "suppressed",
                "created_at",
            ),
        ),
        "contact": asdict(contact) if contact else None,
        "data_quality_issues": [
            _row(i, ("code", "field", "suggestion", "resolved"))
            for i in db.scalars(
                select(DataQualityIssue).where(DataQualityIssue.customer_id == customer.id)
            )
        ],
        "social_accounts": [
            {
                **_row(
                    a,
                    (
                        "platform",
                        "handle",
                        "url",
                        "status",
                        "account_type",
                        "activity",
                        "followers",
                        "collected_at",
                    ),
                ),
                "posts": [
                    _row(
                        p,
                        (
                            "permalink",
                            "posted_at",
                            "caption_excerpt",
                            "hashtags",
                            "metrics",
                            "removed_at",
                        ),
                    )
                    for p in db.scalars(select(SocialPost).where(SocialPost.account_id == a.id))
                ],
            }
            for a in accounts
        ],
        "web_pages": [
            _row(s, ("final_url", "title", "fetched_at", "http_status"))
            for s in db.scalars(select(Source).where(Source.customer_id == customer.id))
        ],
        "claims": [
            {
                **_row(c, ("text", "field", "status", "basis", "observed_at")),
                "evidence": [
                    _row(e, ("source_type", "quote", "image_description", "accessed_at"))
                    for e in db.scalars(select(Evidence).where(Evidence.claim_id == c.id))
                ],
            }
            for c in claims
        ],
        "reports": [
            {
                **_row(r, ("version", "created_at", "summary", "pitch")),
                "opportunities": [
                    _row(o, ("rank", "product_ref", "title", "rationale"))
                    for o in db.scalars(select(Opportunity).where(Opportunity.report_id == r.id))
                ],
            }
            for r in reports
        ],
        "calls": [
            _row(c, ("outcome", "note", "follow_up_on", "created_at"))
            for c in db.scalars(
                select(CallLog)
                .where(CallLog.customer_id == customer.id)
                .order_by(CallLog.created_at)
            )
        ],
        # Ask Culet conversations about them (D91): what was asked and answered.
        "chats": [
            {
                **_row(t, ("title", "created_at")),
                "messages": [
                    {"role": m.role, "kind": m.kind, "body": m.body, "created_at": m.created_at}
                    for m in db.scalars(
                        select(ChatMessage)
                        .where(ChatMessage.thread_id == t.id)
                        .order_by(ChatMessage.created_at)
                    )
                ],
            }
            for t in db.scalars(select(ChatThread).where(ChatThread.customer_id == customer.id))
        ],
        "feedback": [
            _row(f, ("verdict", "subject_text", "note", "created_at"))
            for f in db.scalars(select(Feedback).where(Feedback.customer_id == customer.id))
        ],
        "processing_log": [
            _row(a, ("action", "created_at"))
            for a in db.scalars(select(AuditLog).where(AuditLog.target == str(customer.id)))
        ],
    }
    return json.dumps(data, indent=2, default=str, ensure_ascii=False).encode("utf-8")


def _row(obj: object, fields: tuple[str, ...]) -> dict[str, Any]:
    return {name: getattr(obj, name) for name in fields}
