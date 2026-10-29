"""Find a customer's website from its company name and city with a web search API.

Used only when the file gave no website and no business email domain. The query holds the
company name, city and country, never contact fields (DECISIONS D6). Search only proposes
addresses: each one is fetched and scored like any other candidate, so a weak match still goes
to a person in Review.
"""

import hashlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import httpx

from app.config import Settings

# Sites that list or mention businesses but are not their own website.
_NOT_A_WEBSITE = (
    "facebook.com", "instagram.com", "linkedin.com", "twitter.com", "x.com", "youtube.com",
    "tiktok.com", "pinterest.com", "yelp.com", "yellowpages.com", "yp.com", "bbb.org",
    "mapquest.com", "manta.com", "zoominfo.com", "dnb.com", "bloomberg.com", "crunchbase.com",
    "opencorporates.com", "bizapedia.com", "buzzfile.com", "chamberofcommerce.com",
    "wikipedia.org", "amazon.com", "etsy.com", "ebay.com", "google.com", "apple.com",
    "foursquare.com", "tripadvisor.com", "glassdoor.com", "indeed.com", "rapaport.com",
    "jewelers.org", "dandb.com", "cylex.us.com", "hotfrog.com", "superpages.com",
    "nextdoor.com", "angi.com", "thumbtack.com", "houzz.com", "alibaba.com", "made-in-china.com",
)  # fmt: skip


def _records(value: object) -> list[dict[str, Any]]:
    """The dict items of a JSON list (anything else is ignored)."""
    if not isinstance(value, list):
        return []
    return [cast(dict[str, Any], v) for v in cast(list[object], value) if isinstance(v, dict)]


class SearchError(Exception):
    """The search call failed; the customer waits in Review for a website instead."""


@dataclass
class SearchHit:
    url: str
    title: str


@dataclass
class SearchCall:
    """One billable search, recorded in provider_calls like any other source call."""

    adapter: str
    results: int
    cost_inr: Decimal
    latency_ms: int
    status: str
    error_kind: str | None = None
    prior: tuple["SearchCall", ...] = ()  # earlier calls in a fallback chain, to log as well


class WebSearch(Protocol):
    name: str

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]: ...


class _HttpSearch:
    name = "search"

    def __init__(self, settings: Settings, key: str, client: httpx.Client | None = None) -> None:
        self._key = key
        self._cost = settings.search_inr_per_query
        self._count = settings.search_results
        self._client = client or httpx.Client(timeout=settings.crawler_timeout_seconds)

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        raise NotImplementedError  # each provider reads its own response shape

    def _call(self, url: str, method: str = "GET", **kw: Any) -> tuple[dict[str, Any], SearchCall]:
        clock = time.monotonic()
        try:
            response = self._client.request(method, url, **kw)
        except httpx.HTTPError as exc:
            raise SearchError(f"{self.name}: {type(exc).__name__}") from exc
        latency = int((time.monotonic() - clock) * 1000)
        if response.status_code >= 400:
            kind = {401: "auth", 403: "auth", 429: "rate_limited"}.get(
                response.status_code, "unavailable"
            )
            raise SearchError(f"{self.name}: HTTP {response.status_code} ({kind})")
        body: object = response.json()
        return (cast(dict[str, Any], body) if isinstance(body, dict) else {}), SearchCall(
            self.name, 0, self._cost, latency, "ok"
        )


class BraveSearch(_HttpSearch):
    name = "search:brave"

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        # The country is already in the query; Brave rejects country codes it doesn't list.
        params: dict[str, str | int] = {"q": query, "count": self._count}
        body, call = self._call(
            "https://api.search.brave.com/res/v1/web/search",
            params=params,
            headers={"Accept": "application/json", "X-Subscription-Token": self._key},
        )
        web: object = body.get("web")
        results = (
            _records(cast(dict[str, Any], web).get("results")) if isinstance(web, dict) else []
        )
        hits = [SearchHit(str(r["url"]), str(r.get("title", ""))) for r in results if r.get("url")]
        call.results = len(hits)
        return hits, call


class GoogleSearch(_HttpSearch):
    name = "search:google"

    def __init__(
        self, settings: Settings, key: str, cx: str, client: httpx.Client | None = None
    ) -> None:
        super().__init__(settings, key, client)
        self._cx = cx

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        params: dict[str, str | int] = {
            "key": self._key, "cx": self._cx, "q": query, "num": min(self._count, 10),
        }  # fmt: skip
        if country:
            params["gl"] = country.lower()
        body, call = self._call("https://www.googleapis.com/customsearch/v1", params=params)
        items = _records(body.get("items"))
        hits = [SearchHit(str(i["link"]), str(i.get("title", ""))) for i in items if i.get("link")]
        call.results = len(hits)
        return hits, call


class SerperSearch(_HttpSearch):
    """Google results through serper.dev."""

    name = "search:serper"

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        payload: dict[str, str | int] = {"q": query, "num": self._count}
        if country:
            payload["gl"] = country.lower()
        body, call = self._call(
            "https://google.serper.dev/search", "POST", json=payload,
            headers={"X-API-KEY": self._key, "Content-Type": "application/json"},
        )  # fmt: skip
        organic = _records(body.get("organic"))
        hits = [
            SearchHit(str(o["link"]), str(o.get("title", ""))) for o in organic if o.get("link")
        ]
        call.results = len(hits)
        return hits, call


class ExaSearch(_HttpSearch):
    name = "search:exa"

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        body, call = self._call(
            "https://api.exa.ai/search", "POST",
            json={"query": query, "numResults": self._count, "type": "keyword"},
            headers={"x-api-key": self._key, "Content-Type": "application/json"},
        )  # fmt: skip
        results = _records(body.get("results"))
        hits = [
            SearchHit(str(r["url"]), str(r.get("title") or "")) for r in results if r.get("url")
        ]
        call.results = len(hits)
        return hits, call


class FirecrawlSearch(_HttpSearch):
    """Firecrawl's hosted search API (an HTTP call only; none of its AGPL code is used)."""

    name = "search:firecrawl"

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        payload: dict[str, str | int] = {"query": query, "limit": self._count}
        if country:
            payload["country"] = country.upper()
        body, call = self._call(
            "https://api.firecrawl.dev/v1/search", "POST", json=payload,
            headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
        )  # fmt: skip
        data = _records(body.get("data"))
        hits = [SearchHit(str(d["url"]), str(d.get("title") or "")) for d in data if d.get("url")]
        call.results = len(hits)
        return hits, call


class SearxngSearch:
    """A self-hosted SearXNG instance (no key, no per-query fee). It gathers results from
    public engines, so heavy use from one address can be throttled: keep ddgs as fallback."""

    name = "search:searxng"

    def __init__(self, base_url: str, *, timeout: float, count: int,
                 client: httpx.Client | None = None) -> None:  # fmt: skip
        self._count = count
        self._client = client or httpx.Client(base_url=base_url, timeout=timeout)

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        clock = time.monotonic()
        params = {"q": query, "format": "json", "safesearch": 0}
        try:
            response = self._client.get("/search", params=params)
        except httpx.HTTPError as exc:
            raise SearchError(f"{self.name}: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise SearchError(f"{self.name}: HTTP {response.status_code}")
        body: object = response.json()
        rows = _records(cast(dict[str, Any], body).get("results")) if isinstance(body, dict) else []
        hits = [SearchHit(str(r["url"]), str(r.get("title") or "")) for r in rows if r.get("url")]
        hits = hits[: self._count]
        latency = int((time.monotonic() - clock) * 1000)
        return hits, SearchCall(self.name, len(hits), Decimal(0), latency, "ok")


class DdgsSearch:
    """DuckDuckGo through the ddgs library (no key, unofficial, rate-limited)."""

    name = "search:ddgs"

    def __init__(self, *, count: int, text: Callable[..., list[dict[str, Any]]] | None = None):
        self._count = count
        self._text = text

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        clock = time.monotonic()
        try:
            if self._text is None:
                from ddgs import DDGS  # pyright: ignore[reportUnknownVariableType]  # untyped

                rows = DDGS().text(query, max_results=self._count)
            else:
                rows = self._text(query, max_results=self._count)
        except Exception as exc:  # ddgs raises its own errors for rate limits and timeouts
            raise SearchError(f"{self.name}: {type(exc).__name__}") from exc
        hits = [SearchHit(str(r["href"]), str(r.get("title") or "")) for r in rows if r.get("href")]
        latency = int((time.monotonic() - clock) * 1000)
        return hits, SearchCall(self.name, len(hits), Decimal(0), latency, "ok")


class FallbackSearch:
    """Try the main search; if it fails or finds nothing, ask the backup."""

    def __init__(self, primary: WebSearch, backup: WebSearch) -> None:
        self._primary, self._backup = primary, backup
        self.name = primary.name

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        try:
            hits, first = self._primary.search(query, country=country)
            if hits:
                return hits, first
        except SearchError:
            first = SearchCall(self._primary.name, 0, Decimal(0), 0, "error", "unavailable")
        hits, call = self._backup.search(query, country=country)
        # The main search may have been billed even when it found nothing: log both.
        return hits, replace(call, prior=(first, *call.prior))


_PROVIDERS: dict[str, type[_HttpSearch]] = {
    "brave": BraveSearch, "serper": SerperSearch, "exa": ExaSearch, "firecrawl": FirecrawlSearch,
}  # fmt: skip

# One client per configuration, shared by the worker threads. Keyed by a fingerprint of
# the API key so the key itself is not kept as a dictionary key.
_cache: dict[tuple[str, str, str | None], WebSearch] = {}
_cache_lock = threading.Lock()


def get_search(settings: Settings) -> WebSearch | None:
    """The configured search (with its fallback), or None when it needs a key that isn't set."""
    search = _main_search(settings)
    if (
        search is not None
        and settings.search_fallback == "ddgs"
        and settings.search_provider != "ddgs"
    ):
        return FallbackSearch(search, DdgsSearch(count=settings.search_results))
    return search


def _main_search(settings: Settings) -> WebSearch | None:
    if settings.search_provider == "searxng":
        return SearxngSearch(settings.searxng_url, timeout=settings.crawler_timeout_seconds,
                             count=settings.search_results)  # fmt: skip
    if settings.search_provider == "ddgs":
        return DdgsSearch(count=settings.search_results)
    if settings.search_api_key is None:
        return None
    key = settings.search_api_key.get_secret_value()
    fingerprint = hashlib.sha256(key.encode()).hexdigest()[:16]
    ident = (settings.search_provider, fingerprint, settings.search_google_cx)
    with _cache_lock:
        if ident not in _cache:
            if settings.search_provider == "google":
                if not settings.search_google_cx:
                    return None  # Google needs a search engine id as well as the key
                _cache[ident] = GoogleSearch(settings, key, settings.search_google_cx)
            else:
                _cache[ident] = _PROVIDERS[settings.search_provider](settings, key)
        return _cache[ident]


def query_for(
    company_name: str,
    city: str | None,
    country: str | None,
    *,
    region: str | None = None,
    terms: str | None = None,
) -> str:
    """'{name} {city} {state} {trade terms}'; the country only when there is no state."""
    place = (city, region) if region else (city, country)
    return " ".join(part for part in (company_name, *place, terms) if part)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def website_candidates(hits: list[SearchHit], limit: int = 3) -> list[str]:
    """Homepages of the top results that could be the business's own site, best first."""
    found: list[str] = []
    seen: set[str] = set()
    for hit in hits:
        parts = urlsplit(hit.url)
        host = _host(hit.url)
        if parts.scheme not in ("http", "https") or not host or host in seen:
            continue
        if any(host == d or host.endswith("." + d) for d in _NOT_A_WEBSITE):
            continue
        seen.add(host)
        found.append(f"{parts.scheme}://{parts.hostname}/")
        if len(found) == limit:
            break
    return found
