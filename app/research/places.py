"""Google business profile and reviews (D114): what the public listing and its customers say.

One Serper places search finds the listing (matched on their confirmed website, else a near
identical name in the same town); one more call reads its newest reviews. Both are stored as
sources and read by the extraction step like any page, so every fact taken from them quotes
the review it comes from. Reviewer names are never stored. Runs only with Serper set up; a
listing read in the last 30 days is not paid for again.
"""

import datetime as dt
import hashlib
import json
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

import httpx
from rapidfuzz import fuzz
from sqlalchemy import select

from app.config import Settings
from app.intake.normalize import company_key, normalize_website
from app.models import Customer, ProviderCall, Source
from app.research.pipeline import StepContext, StepResult, record_provider_calls
from app.research.website import registrable

PLACES_ADAPTER = "google_places:1"
REVIEWS_ADAPTER = "google_reviews:1"
GOOGLE_ADAPTERS = (PLACES_ADAPTER, REVIEWS_ADAPTER)
FRESH_DAYS = 30
NAME_MATCH = 97  # all but a typo: "A & G" is not "A & N"
MAX_REVIEWS = 20
REVIEW_CHARS = 600


@dataclass
class Place:
    title: str
    category: str | None
    rating: float | None
    rating_count: int | None
    address: str | None
    website: str | None
    cid: str

    @property
    def url(self) -> str:
        return f"https://maps.google.com/?cid={self.cid}"


@dataclass
class Call:
    adapter: str
    results: int
    latency_ms: int
    status: str
    error_kind: str | None = None


class PlacesClient:
    """Serper's Google Maps places and reviews endpoints."""

    def __init__(self, key: str, client: httpx.Client | None = None, timeout: float = 20) -> None:
        self._key = key
        self._client = client or httpx.Client(timeout=timeout)

    def _post(
        self, path: str, payload: dict[str, Any], adapter: str
    ) -> tuple[dict[str, Any], Call]:
        clock = time.monotonic()
        try:
            response = self._client.post(
                f"https://google.serper.dev/{path}", json=payload,
                headers={"X-API-KEY": self._key, "Content-Type": "application/json"},
            )  # fmt: skip
        except httpx.HTTPError as exc:
            return {}, Call(adapter, 0, int((time.monotonic() - clock) * 1000), "error",
                            type(exc).__name__[:40])  # fmt: skip
        latency = int((time.monotonic() - clock) * 1000)
        if response.status_code >= 400:
            return {}, Call(adapter, 0, latency, "error", f"http_{response.status_code}")
        try:
            body: object = response.json()
        except ValueError:
            return {}, Call(adapter, 0, latency, "error", "not_json")
        return (cast(dict[str, Any], body) if isinstance(body, dict) else {}), Call(
            adapter, 0, latency, "ok"
        )

    def find(self, query: str, country: str | None) -> tuple[list[Place], Call]:
        payload: dict[str, Any] = {"q": query}
        if country:
            payload["gl"] = country.lower()
        body, call = self._post("places", payload, "places:serper")
        places: list[Place] = []
        for raw in cast(list[Any], body.get("places") or []):
            if not isinstance(raw, dict):
                continue
            p = cast(dict[str, Any], raw)
            if not p.get("cid") or not p.get("title"):
                continue
            places.append(Place(
                title=str(p["title"]), category=_str(p.get("category")),
                rating=float(p["rating"]) if isinstance(p.get("rating"), int | float) else None,
                rating_count=int(p["ratingCount"]) if isinstance(p.get("ratingCount"), int)
                else None,
                address=_str(p.get("address")), website=_str(p.get("website")), cid=str(p["cid"]),
            ))  # fmt: skip
        call.results = len(places)
        return places, call

    def reviews(self, cid: str) -> tuple[list[dict[str, Any]], Call]:
        """The newest reviews, without who wrote them."""
        body, call = self._post("reviews", {"cid": cid}, "reviews:serper")
        kept: list[dict[str, Any]] = []
        for raw in cast(list[Any], body.get("reviews") or [])[:MAX_REVIEWS]:
            if not isinstance(raw, dict):
                continue
            r = cast(dict[str, Any], raw)
            text = " ".join(str(r.get("snippet") or "").split())[:REVIEW_CHARS]
            if text:
                kept.append({"rating": r.get("rating"), "date": _str(r.get("isoDate")),
                             "text": text})  # fmt: skip
        call.results = len(kept)
        return kept, call


def _str(value: object) -> str | None:
    return str(value).strip() or None if value is not None else None


def _key(name: str) -> str:
    return company_key(name) or name.casefold()


# A listing found by name alone must be in the trade: "A & G Design", a kitchen remodeler,
# once passed for "A & N Design" on a near-identical name (D114).
_TRADE_CATEGORY = re.compile(r"jewel|diamond|gold|silver|watch|gem|pawn|bridal|engagement", re.I)


def match(customer: Customer, places: list[Place]) -> Place | None:
    """Their listing: the one on their confirmed website, else one with the same name in their
    town and a jewellery-trade category. Anything less certain is no match."""
    site = customer.resolved_website if customer.website_status == "confirmed" else None
    host = normalize_website(site)[1] if site else None
    names = [n for n in (customer.trading_name, customer.company_name) if n]
    city = (customer.city or "").casefold()
    for place in places:
        place_host = normalize_website(place.website)[1] if place.website else None
        if host and place_host and registrable(host) == registrable(place_host):
            return place
    for place in places:
        same_name = any(_key(n) == _key(place.title)
                        or fuzz.token_sort_ratio(_key(n), _key(place.title)) >= NAME_MATCH
                        for n in names)  # fmt: skip
        in_town = bool(city) and city in (place.address or "").casefold()
        in_trade = bool(place.category) and bool(_TRADE_CATEGORY.search(place.category or ""))
        if same_name and in_town and in_trade:
            return place
    return None


def _source(ctx: StepContext, adapter: str, place: Place, text: str, raw: dict[str, Any]) -> None:
    body = json.dumps(raw, ensure_ascii=False).encode("utf-8")
    ctx.db.add(Source(
        tenant_id=ctx.customer.tenant_id, customer_id=ctx.customer.id, run_id=ctx.run.id,
        url=place.url, final_url=place.url, fetched_at=dt.datetime.now(dt.UTC), http_status=200,
        content_type="application/json", content_hash=hashlib.sha256(body).hexdigest(),
        raw=body, title=place.title[:500], text=text, adapter=adapter,
    ))  # fmt: skip


def places_step(ctx: StepContext) -> StepResult:
    settings: Settings = ctx.settings
    if settings.search_provider != "serper" or settings.search_api_key is None:
        return StepResult()  # the listing comes through Serper only; nothing to say without it
    customer = ctx.customer
    since = dt.datetime.now(dt.UTC) - dt.timedelta(days=FRESH_DAYS)
    recent = ctx.db.scalar(
        select(Source.id).where(Source.customer_id == customer.id,
                                Source.adapter == PLACES_ADAPTER, Source.fetched_at >= since)
        .limit(1)
    )  # fmt: skip
    name = customer.trading_name or customer.company_name
    if recent is not None or not name:
        return StepResult()
    client = PlacesClient(settings.search_api_key.get_secret_value(),
                          timeout=settings.crawler_timeout_seconds)  # fmt: skip
    query = " ".join(p for p in (name, customer.city) if p)
    places, find_call = client.find(query, customer.country)
    calls = [find_call]
    place = match(customer, places)
    if place is not None:
        _source(ctx, PLACES_ADAPTER, place, _profile_text(place), {
            "title": place.title, "category": place.category, "rating": place.rating,
            "rating_count": place.rating_count, "address": place.address,
            "website": place.website, "cid": place.cid,
        })  # fmt: skip
        reviews, review_call = client.reviews(place.cid)
        calls.append(review_call)
        if reviews:
            lines = [f"Review, {r['rating']} stars, {(r['date'] or '')[:10]}: {r['text']}"
                     for r in reviews]  # fmt: skip
            _source(ctx, REVIEWS_ADAPTER, place, "\n".join(lines), {"reviews": reviews})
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
    spent = sum((cost for c in calls if c.status == "ok"), Decimal(0))
    return StepResult(cost_inr=spent)


def _profile_text(place: Place) -> str:
    parts = [f"Google business profile: {place.title}."]
    if place.category:
        parts.append(f"Category: {place.category}.")
    if place.rating is not None and place.rating_count is not None:
        parts.append(f"Google rating {place.rating:g} from {place.rating_count} reviews.")
    if place.address:
        parts.append(f"Address on Google: {place.address}.")
    return " ".join(parts)


def google_profile(db: Any, customer_id: Any) -> dict[str, Any] | None:
    """The newest stored listing, for the briefing's profile card."""
    row = db.scalar(
        select(Source).where(Source.customer_id == customer_id, Source.adapter == PLACES_ADAPTER)
        .order_by(Source.fetched_at.desc()).limit(1)
    )  # fmt: skip
    if row is None:
        return None
    data = cast(dict[str, Any], json.loads(row.raw or b"{}"))
    return {**data, "url": row.url}
