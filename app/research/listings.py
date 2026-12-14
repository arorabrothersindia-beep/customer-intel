"""Yelp and Manta listings (D143): what the business directories say about the company.

Yelp disallows every crawler in its robots.txt and Manta turns automated visitors away, so their
pages are never opened. Their listings are found through Google results instead (Serper): the
title, the summary line and Yelp's star rating show there. A listing counts as theirs when its
phone matches the one on file (compared on this server only, never searched), else when the
name matches and it is in their town. Stored as sources like the Google profile, so the
extraction step reads them and the report quotes them; the listing's phone number is not kept.
Runs only with Serper set up; listings read in the last 30 days are not paid for again.
"""

import datetime as dt
import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import httpx
from rapidfuzz import fuzz
from sqlalchemy import select

from app.config import Settings
from app.intake.normalize import company_key
from app.models import Customer, ProviderCall, Source
from app.pii.crypto import cipher_for
from app.pii.vault import MatchHints, matching_hints
from app.research.pipeline import StepContext, StepResult, record_provider_calls
from app.research.website import distinctive

YELP_ADAPTER = "yelp_listing:1"
MANTA_ADAPTER = "manta_listing:1"
LISTING_ADAPTERS = (YELP_ADAPTER, MANTA_ADAPTER)
FRESH_DAYS = 30
NAME_MATCH = 85  # "Ozel Jewelers" for "Ozel Fine Jewelry" needs the town as well
SNIPPET_CHARS = 400


@dataclass(frozen=True)
class Directory:
    name: str
    adapter: str
    hosts: tuple[str, ...]
    path: str  # a company's own listing page, not a search or category page
    site: str  # the search operator


YELP = Directory("Yelp", YELP_ADAPTER, ("yelp.com",), "/biz/", "yelp.com/biz")
MANTA = Directory("Manta", MANTA_ADAPTER, ("manta.com",), "/c/", "manta.com/c")
DIRECTORIES = (YELP, MANTA)


@dataclass
class Listing:
    directory: str
    title: str
    url: str
    snippet: str
    rating: float | None
    rating_count: int | None

    @property
    def name(self) -> str:
        """The business name in the title: "Ozel Jewelers - Victorville, CA" is "Ozel Jewelers"."""
        head = re.split(r"\s+[-|]\s+", self.title, maxsplit=1)[0]
        return head.strip()


@dataclass
class Call:
    adapter: str
    results: int
    latency_ms: int
    status: str
    error_kind: str | None = None


def canonical(url: str, directory: Directory) -> str | None:
    """The listing's own address (no paging or tracking), or None when the result is not a
    company listing on that directory."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").removeprefix("m.")
    if not any(host == h or host.endswith("." + h) for h in directory.hosts):
        return None
    if not parts.path.startswith(directory.path) or len(parts.path) <= len(directory.path):
        return None
    return urlunsplit(("https", f"www.{directory.hosts[0]}", parts.path.rstrip("/"), "", ""))


def search(key: str, query: str, country: str | None, directory: Directory,
           client: httpx.Client) -> tuple[list[Listing], Call]:  # fmt: skip
    """One Google search for this directory's listings."""
    payload: dict[str, Any] = {"q": query, "num": 10}
    if country:
        payload["gl"] = country.lower()
    clock = time.monotonic()
    try:
        response = client.post(
            "https://google.serper.dev/search", json=payload,
            headers={"X-API-KEY": key, "Content-Type": "application/json"},
        )  # fmt: skip
    except httpx.HTTPError as exc:
        return [], Call(directory.adapter, 0, int((time.monotonic() - clock) * 1000), "error",
                        type(exc).__name__[:40])  # fmt: skip
    latency = int((time.monotonic() - clock) * 1000)
    if response.status_code >= 400:
        return [], Call(directory.adapter, 0, latency, "error", f"http_{response.status_code}")
    try:
        body: object = response.json()
    except ValueError:
        return [], Call(directory.adapter, 0, latency, "error", "not_json")
    organic = cast(dict[str, Any], body).get("organic") if isinstance(body, dict) else None
    found: dict[str, Listing] = {}
    for raw in cast(list[Any], organic or []):
        if not isinstance(raw, dict):
            continue
        o = cast(dict[str, Any], raw)
        url = canonical(str(o.get("link") or ""), directory)
        if url is None or url in found:
            continue
        rating = o.get("rating")
        count = o.get("ratingCount")
        found[url] = Listing(
            directory.name, " ".join(str(o.get("title") or "").split()), url,
            " ".join(str(o.get("snippet") or "").split())[:SNIPPET_CHARS],
            float(rating) if isinstance(rating, int | float) else None,
            int(count) if isinstance(count, int) else None,
        )  # fmt: skip
    return list(found.values()), Call(directory.adapter, len(found), latency, "ok")


def _key(name: str) -> str:
    return company_key(name) or name.casefold()


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _same_name(ours: str, listed: str) -> bool:
    """The same business name, give or take the trade words: "Ozel Fine Jewelry" is listed as
    "Ozel Jewelers". "A & G Design" is not "A & N Design"."""
    a, b = _key(ours), _key(listed)
    words = distinctive(a)
    return fuzz.token_set_ratio(a, b) >= NAME_MATCH or (bool(words) and words == distinctive(b))


def match(customer: Customer, listings: list[Listing], hints: MatchHints) -> Listing | None:
    """Their listing: the one with their phone number, else the same name in their town.
    A branch elsewhere or a namesake is no match."""
    phone = hints.phone_digits
    if phone and len(phone) >= 7:
        for listing in listings:
            if phone[-10:] in _digits(listing.snippet):
                return listing
    names = [n for n in (customer.trading_name, customer.company_name) if n]
    city = (customer.city or "").casefold()
    if not names or not city:
        return None
    for listing in listings:
        where = f"{listing.title} {listing.snippet}".casefold()
        if city not in where:
            continue
        if any(_same_name(n, listing.name) for n in names):
            return listing
    return None


def listing_text(listing: Listing) -> str:
    parts = [f"{listing.directory} listing: {listing.title}."]
    if listing.rating is not None:
        reviews = f" from {listing.rating_count} reviews" if listing.rating_count else ""
        parts.append(f"{listing.directory} rating {listing.rating:g} stars{reviews}.")
    if listing.snippet:
        parts.append(f"{listing.directory} summary: {listing.snippet}")
    return " ".join(parts)


PHONE = re.compile(r"\(?\+?\d[\d\s().-]{7,}\d")


def without_phones(text: str) -> str:
    """The listing's phone was only for matching: it is not kept, like the Google profile's."""
    text = re.sub(r"\s*,(\s*,)+", ",", PHONE.sub("", text))
    return " ".join(text.split()).replace(" ,", ",").strip(" ,")


def _source(ctx: StepContext, adapter: str, found: Listing) -> None:
    listing = replace(found, snippet=without_phones(found.snippet))
    body = json.dumps(asdict(listing), ensure_ascii=False).encode("utf-8")
    ctx.db.add(Source(
        tenant_id=ctx.customer.tenant_id, customer_id=ctx.customer.id, run_id=ctx.run.id,
        url=listing.url, final_url=listing.url, fetched_at=dt.datetime.now(dt.UTC),
        http_status=200, content_type="application/json",
        content_hash=hashlib.sha256(body).hexdigest(), raw=body, title=listing.title[:500],
        text=listing_text(listing), adapter=adapter,
    ))  # fmt: skip


def listings_step(ctx: StepContext) -> StepResult:
    settings: Settings = ctx.settings
    if settings.search_provider != "serper" or settings.search_api_key is None:
        return StepResult()  # found through Google results only
    customer = ctx.customer
    since = dt.datetime.now(dt.UTC) - dt.timedelta(days=FRESH_DAYS)
    recent = ctx.db.scalar(
        select(Source.id).where(Source.customer_id == customer.id,
                                Source.adapter.in_(LISTING_ADAPTERS), Source.fetched_at >= since)
        .limit(1)
    )  # fmt: skip
    name = customer.trading_name or customer.company_name
    if recent is not None or not name:
        return StepResult()
    # Matched here only: the phone is never part of a query (D6).
    hints = matching_hints(
        ctx.db, cipher_for(ctx.settings), customer_id=customer.id, country=customer.country
    )
    key = settings.search_api_key.get_secret_value()
    calls: list[Call] = []
    with httpx.Client(timeout=settings.crawler_timeout_seconds) as client:
        for directory in DIRECTORIES:
            query = " ".join(p for p in (name, customer.city, customer.region) if p)
            found, call = search(key, f"{query} site:{directory.site}", customer.country,
                                 directory, client)  # fmt: skip
            calls.append(call)
            listing = match(customer, found, hints)
            if listing is not None:
                _source(ctx, directory.adapter, listing)
    cost = settings.search_inr_per_query
    record_provider_calls([
        ProviderCall(
            tenant_id=customer.tenant_id, run_id=ctx.run.id, customer_id=customer.id,
            platform="web", adapter=c.adapter, operation="search", results=c.results, units=1,
            cost_inr=cost if c.status == "ok" else Decimal(0), latency_ms=c.latency_ms,
            status=c.status, error_kind=c.error_kind,
        )
        for c in calls
    ])  # fmt: skip
    return StepResult(cost_inr=sum((cost for c in calls if c.status == "ok"), Decimal(0)))


def directory_listings(db: Any, customer_id: Any) -> list[dict[str, Any]]:
    """The newest stored listing on each directory, for the report."""
    out: list[dict[str, Any]] = []
    for directory in DIRECTORIES:
        row = db.scalar(
            select(Source).where(Source.customer_id == customer_id,
                                 Source.adapter == directory.adapter)
            .order_by(Source.fetched_at.desc()).limit(1)
        )  # fmt: skip
        if row is not None:
            out.append(cast(dict[str, Any], json.loads(row.raw or b"{}")))
    return out
