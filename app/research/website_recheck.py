"""Re-check websites a search confirmed before today's name rules (out-1).

D73 tightened how a search hit is matched to a company, but customers confirmed earlier kept
their verdict: "A&D Diamonds Inc" stayed confirmed as Ada Diamonds and its briefing described
the other company. This scores each search-confirmed customer's stored homepage again with the
current rules (no fetch, no search, no model call). One that would not be confirmed today goes
back to Review, and its latest run waits there, so a decision re-researches it from the website
step. Human decisions (website_source "manual") and supplied or email sites are never touched.

    python -m app.cli recheck-websites           # list what would go back to Review
    python -m app.cli recheck-websites --apply   # send them back
"""

import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.config import Settings
from app.crawl.fetcher import FetchResult
from app.models import Customer, ResearchRun, Source
from app.pii.crypto import cipher_for
from app.pii.vault import matching_hints
from app.research.inputs import ResearchInput
from app.research.pipeline import WEBSITE_ADAPTER, same_site
from app.research.website import settle_page


@dataclass(frozen=True, slots=True)
class Recheck:
    customer_id: uuid.UUID
    company: str | None
    website: str
    confidence: float


def recheck_search_websites(db: Session, settings: Settings, *, apply: bool) -> list[Recheck]:
    """Search-confirmed websites the current rules would not confirm; sent back to Review
    (and their latest finished run set to wait there) when `apply` is true."""
    cipher = cipher_for(settings)
    found: list[Recheck] = []
    customers = db.scalars(
        select(Customer).where(
            Customer.website_status == "confirmed",
            Customer.website_source == "search",
            Customer.resolved_website.is_not(None),
            Customer.status != "merged",
        )
    ).all()
    for customer in customers:
        site = customer.resolved_website or ""
        page = _stored_homepage(db, customer, site)
        if page is None:
            continue  # nothing stored to score; the next research run decides afresh
        hints = matching_hints(db, cipher, customer_id=customer.id, country=customer.country)
        result = settle_page(
            ResearchInput.from_customer(customer), page, "search", hints,
            confirm_threshold=settings.website_confirm_threshold,
        )  # fmt: skip
        if result.outcome == "confirmed":
            continue
        found.append(Recheck(customer.id, customer.company_name, site, result.confidence))
        if not apply:
            continue
        customer.website_status = "review"
        customer.website_confidence = result.confidence
        customer.website_signals = {
            **(customer.website_signals or {}), **result.signals, "rechecked": True,
        }  # fmt: skip
        run = db.scalar(
            select(ResearchRun)
            .where(ResearchRun.customer_id == customer.id)
            .order_by(ResearchRun.created_at.desc())
            .limit(1)
        )
        if run is not None and run.status in ("done", "partial"):
            run.status = "review"  # a Review decision re-runs it from the website step
        audit.record(
            db, tenant_id=customer.tenant_id, user_id=None, action="website.rechecked",
            target=str(customer.id), details={"confidence": result.confidence},
        )  # fmt: skip
    return found


def _stored_homepage(db: Session, customer: Customer, site: str) -> FetchResult | None:
    """The newest stored copy of the confirmed site's homepage (else its shortest page)."""
    rows = db.execute(
        select(Source.id, Source.final_url)
        .where(
            Source.customer_id == customer.id,
            Source.adapter == WEBSITE_ADAPTER,
            Source.http_status < 400,
            Source.text.is_not(None),
        )
        .order_by(Source.fetched_at.desc())
    ).all()
    pages = [(i, url) for i, url in rows if same_site(url, site)]
    if not pages:
        return None
    source_id, _ = min(pages, key=lambda p: len(urlsplit(p[1]).path.strip("/")))
    source = db.get(Source, source_id)
    if source is None or not source.raw:
        return None
    return FetchResult(
        url=source.url, final_url=source.final_url, status=source.http_status,
        content_type=source.content_type, body=source.raw, truncated=False,
    )  # fmt: skip
