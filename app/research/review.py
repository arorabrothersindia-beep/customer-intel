"""Website review queue actions (FR-6): a lead confirms, rejects or supplies the website."""

import uuid
from typing import Literal

from sqlalchemy.orm import Session

from app import audit
from app.intake.normalize import normalize_website
from app.models import Customer
from app.research.queue import requeue_after_review


class ReviewError(ValueError):
    pass


def resolve_website_review(
    db: Session,
    *,
    customer: Customer,
    action: Literal["confirm", "reject", "set_url"],
    url: str | None,
    user_id: uuid.UUID,
    ip: str | None,
) -> None:
    if action == "confirm":
        if not customer.resolved_website:
            raise ReviewError("There is no candidate website to confirm; enter one instead")
        customer.website_status = "confirmed"
    elif action == "reject":
        customer.website_status = "rejected"
        customer.resolved_website = None
    else:
        normalized, _host, issue = normalize_website(url)
        if normalized is None or issue:
            raise ReviewError("Enter a valid website address, e.g. https://example.com")
        customer.website_status = "confirmed"
        customer.resolved_website = normalized
    customer.website_source = "manual"
    customer.website_confidence = 1.0 if customer.website_status == "confirmed" else 0.0
    audit.record(
        db,
        tenant_id=customer.tenant_id,
        user_id=user_id,
        action=f"website.{action}",
        target=str(customer.id),
        ip=ip,
    )
    if customer.website_status == "confirmed":
        requeue_after_review(db, customer=customer)
