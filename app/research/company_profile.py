"""A customer's company profile as structured JSON, built from facts already checked against
their sources.

Every value carries the page or post it came from and a short evidence snippet. A field with no
evidence is null, never a guess. Unverified statements are left out. Company contact details
come only from the company's own structured data (JSON-LD) on its confirmed website; personal
contact details from the uploaded file stay in the vault and are never part of this profile.
"""

import re
import uuid
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crawl.extract import extract
from app.crawl.fetcher import decode_body
from app.crawl.site import normalize
from app.models import Claim, Customer, Source
from app.reports.view import evidence_for
from app.research.jewelry import JewelryProfile, jewelry_profile
from app.research.pipeline import WEBSITE_ADAPTER, same_site
from app.research.profile_types import Evidenced

__all__ = ["CompanyProfile", "Evidenced", "build_profile"]

SNIPPET_CHARS = 240
# Company contact JSON-LD sits on the homepage or the contact/about page; reading every stored
# page's raw HTML on each briefing view took seconds (perf-1), so only this many are read.
CONTACT_PAGES = 6
_LD_JSON = re.compile(rb"ld\+json", re.I)


class CompanyProfile(BaseModel):
    company_name: str | None
    website: str | None
    business_types: list[Evidenced] | None = None
    services: list[Evidenced] | None = None
    products: list[Evidenced] | None = None
    target_customers: list[Evidenced] | None = None
    locations: list[Evidenced] | None = None
    value_props: list[Evidenced] | None = None
    certifications: list[Evidenced] | None = None
    sales_channels: list[Evidenced] | None = None
    recent_activity: list[Evidenced] | None = None
    contact: list[Evidenced] | None = None
    jewelry: JewelryProfile | None = None  # trade specifics, from the same checked facts


# Claim field -> profile field.
_FIELDS: dict[str, str] = {
    "business_model": "business_types",
    "service": "services",
    "product": "products",
    "target_market": "target_customers",
    "location": "locations",
    "positioning": "value_props",
    "certification": "certifications",
    "channel": "sales_channels",
    "activity": "recent_activity",
}


def build_profile(
    db: Session, customer: Customer, run_id: uuid.UUID | None, *, contact: bool = True
) -> CompanyProfile:
    """The profile for one research run (the facts of that run only). Callers that need only
    the jewellery view pass contact=False and skip reading the stored website pages."""
    fields: dict[str, list[Evidenced]] = {}
    every: list[tuple[str, Evidenced]] = []  # all fields, for the jewellery view
    if run_id is not None:
        claims = db.scalars(
            select(Claim)
            .where(Claim.run_id == run_id, Claim.status.in_(("verified", "inferred")))
            .order_by(Claim.status.desc(), Claim.field, Claim.text)  # verified first
        ).all()
        evidence = evidence_for(db, [c.id for c in claims])
        for claim in claims:
            target = _FIELDS.get(claim.field)
            items = [e for e in evidence.get(claim.id, []) if e.quote_found or e.image_description]
            if not items:
                continue  # no usable evidence: leave it out
            first = items[0]
            snippet = first.quote or (
                f"Image: {first.image_description}" if first.image_description else None
            )
            status = cast(Literal["verified", "inferred"], claim.status)
            item = Evidenced(
                value=claim.text, status=status, source_url=first.url,
                snippet=(snippet or "")[:SNIPPET_CHARS] or None,
            )  # fmt: skip
            # A stale signal (older than six months) is history, not a buying signal (out-4).
            every.append(
                ("old_signal" if claim.stale and claim.field == "signal" else claim.field, item)
            )
            if target is not None:
                fields.setdefault(target, []).append(item)
    found = _company_contact(db, customer) if contact else []
    if found:
        fields["contact"] = found
    website = customer.resolved_website if customer.website_status == "confirmed" else None
    jewelry = jewelry_profile(every)
    return CompanyProfile(
        company_name=customer.company_name,
        website=website,
        jewelry=None if jewelry.is_empty() else jewelry,
        **{name: values or None for name, values in fields.items()},  # pyright: ignore[reportArgumentType]
    )


def _company_contact(db: Session, customer: Customer) -> list[Evidenced]:
    """Telephone, email and address the company publishes about itself in JSON-LD."""
    if customer.website_status != "confirmed" or not customer.resolved_website:
        return []
    found: list[Evidenced] = []
    seen: set[tuple[str, str]] = set()
    for source_id, final_url in _contact_pages(db, customer, customer.resolved_website):
        row = db.execute(
            select(Source.raw, Source.content_type).where(Source.id == source_id)
        ).one()
        if not _LD_JSON.search(row.raw):
            continue  # no structured data on the page: nothing to parse for
        facts = extract(decode_body(row.raw, row.content_type), final_url)
        for item in facts.json_ld:
            for key in ("telephone", "email", "address"):
                value = _flat(item.get(key))
                if value and (key, value) not in seen and len(found) < 6:
                    seen.add((key, value))
                    snippet = f'"{key}": "{value}"'[:SNIPPET_CHARS]
                    found.append(
                        Evidenced(value=f"{key}: {value}", status="verified",
                                  source_url=final_url, snippet=snippet)
                    )  # fmt: skip
    return found


def _contact_pages(db: Session, customer: Customer, site: str) -> list[tuple[uuid.UUID, str]]:
    """The newest copy of each stored page of the confirmed site, homepage and contact/about
    pages first, at most CONTACT_PAGES. Addresses only; bodies are read one by one."""
    newest: dict[str, tuple[uuid.UUID, str]] = {}
    for source_id, final_url, status in db.execute(
        select(Source.id, Source.final_url, Source.http_status)
        .where(Source.customer_id == customer.id, Source.adapter == WEBSITE_ADAPTER)
        .order_by(Source.fetched_at.desc())
    ):
        if status >= 400 or not same_site(final_url, site):
            continue
        newest.setdefault(normalize(final_url), (source_id, final_url))

    def rank(url: str) -> int:
        path = urlsplit(url).path.strip("/").casefold()
        if not path:
            return 0
        return 1 if "contact" in path or "about" in path else 2

    pages = sorted(newest.values(), key=lambda page: rank(page[1]))  # stable: newest first
    return pages[:CONTACT_PAGES]


def _flat(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):  # PostalAddress
        parts = [str(v) for k, v in cast(dict[str, Any], value).items()
                 if k != "@type" and isinstance(v, (str, int))]  # fmt: skip
        return ", ".join(parts) or None
    return None
