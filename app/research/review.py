"""Website review queue actions (FR-6): a lead confirms, rejects or supplies the website."""

import datetime as dt
import uuid
from typing import Literal
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.intake.normalize import is_listing_host, normalize_website
from app.models import Customer, SocialAccount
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
    # What the machine had decided, kept before a person overrides it (D73): the quality page
    # and the eval's golden set read how often people agree with it.
    machine = {
        "status": customer.website_status,
        "source": customer.website_source,
        "confidence": customer.website_confidence,
        "host": _site_host(customer.resolved_website),
    }
    if action == "confirm":
        if not customer.resolved_website:
            raise ReviewError("There is no candidate website to confirm; enter one instead")
        customer.website_status = "confirmed"
    elif action == "reject":
        customer.website_status = "rejected"
        customer.resolved_website = None
        _reject_profiles_from_site(db, customer=customer, user_id=user_id)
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
        details={"machine": machine, "host": _site_host(customer.resolved_website)},
    )
    # Either way the run goes on: with the confirmed site, or (rejected) from our records alone.
    requeue_after_review(db, customer=customer)


def accept_given_website(
    db: Session,
    *,
    customer: Customer,
    url: str | None,
    from_image: bool,
    user_id: uuid.UUID,
    ip: str | None,
) -> bool:
    """A website the person gave when searching, typed or on their contact screenshot (D143):
    it is theirs, so research uses it without asking. A directory page or a bad address is not
    a website; False leaves the usual search and check in place. A site a person already
    decided on stays as they decided."""
    normalized, host, issue = normalize_website(url)
    if normalized is None or issue or host is None or is_listing_host(host):
        return False
    if customer.website_source == "manual" and customer.website_status in ("confirmed", "rejected"):
        return False
    customer.website_status = "confirmed"
    customer.resolved_website = normalized
    customer.website_source = "manual"
    customer.website_confidence = 1.0
    customer.website_signals = {"given": "screenshot" if from_image else "typed"}
    audit.record(
        db,
        tenant_id=customer.tenant_id,
        user_id=user_id,
        action="website.given",
        target=str(customer.id),
        ip=ip,
        details={"host": host, "image": from_image},
    )
    requeue_after_review(db, customer=customer)  # a run waiting on the question goes on
    return True


def _site_host(url: str | None) -> str | None:
    """The website's host: company-level, never contact data."""
    return (urlsplit(url).hostname or "").removeprefix("www.") or None if url else None


def _reject_profiles_from_site(db: Session, *, customer: Customer, user_id: uuid.UUID) -> None:
    """Profiles found through a site that turned out to be another company's are that
    company's too. Profiles a person added or decided on stay as they are."""
    now = dt.datetime.now(dt.UTC)
    for account in db.scalars(
        select(SocialAccount).where(
            SocialAccount.customer_id == customer.id,
            SocialAccount.status != "rejected",
            SocialAccount.discovered_via != "manual",
            SocialAccount.decided_by.is_(None),
        )
    ):
        account.status = "rejected"
        account.decided_by = user_id
        account.decided_at = now
