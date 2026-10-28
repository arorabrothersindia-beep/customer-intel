"""Website resolution (F4, FR-6): find the customer's site and decide how sure we are."""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from app.crawl.extract import PageFacts, extract
from app.crawl.fetcher import FetchError, FetchResult, PageFetcher
from app.intake.normalize import company_key
from app.research.inputs import ResearchInput
from app.research.search import SearchCall, SearchError, WebSearch, query_for, website_candidates

Outcome = Literal["confirmed", "review", "rejected", "missing"]

# Words too common in this trade to identify a company on their own.
GENERIC_TOKENS = frozenset(
    {"jewellers", "jewelers", "jewellery", "jewelry", "jewels", "jewel", "diamonds", "diamond",
     "gems", "gem", "gold", "silver", "and", "co", "company", "group", "store", "shop", "the",
     "of", "india", "usa", "uk", "international", "exports", "export", "imports", "trading",
     "traders", "enterprises", "creations", "designs", "fine"}
)  # fmt: skip

PARKED_MARKERS = (
    "this domain is for sale", "buy this domain", "domain may be for sale", "is for sale!",
    "parked free", "domain parking", "this domain has expired", "hugedomains", "sedo.com",
    "dan.com", "afternic", "parkingcrew", "bodis.com", "godaddy.com/domainsearch",
)  # fmt: skip
PARKING_HOSTS = ("sedo.com", "dan.com", "afternic.com", "hugedomains.com", "bodis.com",
                 "parkingcrew.net", "godaddy.com")  # fmt: skip

WEIGHTS = {"name": 0.45, "text": 0.20, "domain": 0.20, "provenance": 0.15}


@dataclass
class WebsiteResult:
    outcome: Outcome
    url: str | None
    confidence: float
    source: str | None
    signals: dict[str, Any] = field(default_factory=dict[str, Any])
    page: FetchResult | None = None
    facts: PageFacts | None = None
    gap: str | None = None
    attempts: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    searches: list[SearchCall] = field(default_factory=list[SearchCall])


def candidates(data: ResearchInput) -> list[tuple[str, str]]:
    """(url, source) pairs to try, most trustworthy first."""
    found: dict[str, str] = {}
    if data.supplied_url:
        found.setdefault(data.supplied_url, "supplied")
        parts = urlsplit(data.supplied_url)
        if parts.hostname and not parts.hostname.startswith("www."):
            found.setdefault(f"{parts.scheme}://www.{parts.hostname}{parts.path}", "supplied")
    if data.business_domain:
        found.setdefault(f"https://{data.business_domain}", "email")
        found.setdefault(f"https://www.{data.business_domain}", "email")
    # Plain-http fallback for small sites without TLS, tried last.
    for url, source in list(found.items()):
        if url.startswith("https://"):
            found.setdefault("http://" + url.removeprefix("https://"), source)
    return list(found.items())


def _search_candidates(
    data: ResearchInput, search: WebSearch
) -> tuple[list[tuple[str, str]], list[SearchCall], str | None]:
    """Addresses a web search proposes for the company name and city, with the call made."""
    if not data.company_name:
        return [], [], "No website, business email or company name to search for"
    try:
        hits, call = search.search(
            query_for(data.company_name, data.city, data.country), country=data.country
        )
    except SearchError:
        failed = SearchCall(search.name, 0, Decimal(0), 0, "error", "unavailable")
        return [], [failed], "Website search failed; add the website in Review"
    urls = website_candidates(hits)
    if not urls:
        return [], [call], "Website search found no site of its own for this company"
    return [(url, "search") for url in urls], [call], None


def resolve_website(
    data: ResearchInput,
    fetcher: PageFetcher,
    *,
    confirm_threshold: float,
    search: WebSearch | None = None,
) -> WebsiteResult:
    options = candidates(data)
    searches: list[SearchCall] = []
    if not options and search is not None:
        options, searches, gap = _search_candidates(data, search)
        if not options:
            return WebsiteResult("missing", None, 0.0, None, gap=gap, searches=searches)
    if not options:
        return WebsiteResult(
            "missing", None, 0.0, None, gap="No website or business email domain to start from"
        )
    found = _resolve(data, fetcher, options, confirm_threshold)
    found.searches = searches
    if found.source == "search" and (found.outcome == "rejected" or found.url is None):
        # Nothing usable among the search results: a person adds the website in Review.
        found.outcome, found.url = "missing", None
        found.gap = found.gap or "Website search found no matching site; add it in Review"
    return found


def _resolve(
    data: ResearchInput,
    fetcher: PageFetcher,
    options: list[tuple[str, str]],
    confirm_threshold: float,
) -> WebsiteResult:

    attempts: list[dict[str, str]] = []
    scored: list[dict[str, Any]] = []  # every candidate that loaded, with its score
    best: WebsiteResult | None = None
    for url, source in options:
        try:
            page = fetcher.fetch(url)
        except FetchError as exc:
            attempts.append({"url": url, "error": exc.reason})
            continue
        if page.status >= 400:
            attempts.append({"url": url, "error": f"HTTP {page.status}"})
            continue
        result = score_page(data, page, source)
        result.attempts = attempts
        scored.append({"url": result.url, "source": source, "confidence": result.confidence,
                       "parked": bool(result.signals.get("parked"))})  # fmt: skip
        if best is None or result.confidence > best.confidence:
            best = result
        # A parked supplied or email domain settles it; a parked search result is just skipped.
        if result.confidence >= confirm_threshold or (
            result.outcome == "rejected" and source != "search"
        ):
            break

    if best is None:
        supplied = any(source == "supplied" for _, source in options)
        reasons = ", ".join(sorted({a["error"] for a in attempts}))
        return WebsiteResult(
            # A website the customer gave us deserves a human look; a guessed email
            # domain that does not answer is simply not a website.
            "review" if supplied else "rejected",
            options[0][0] if supplied else None,
            0.0,
            options[0][1],
            gap=f"Website could not be fetched ({reasons})",
            attempts=attempts,
        )
    if best.outcome != "rejected":
        best.outcome = "confirmed" if best.confidence >= confirm_threshold else "review"
    best.signals["candidates"] = sorted(scored, key=lambda c: -float(c["confidence"]))
    return best


def resolve_company_website(
    company_name: str,
    country: str | None,
    *,
    fetcher: PageFetcher,
    search: WebSearch,
    confirm_threshold: float,
    city: str | None = None,
) -> WebsiteResult:
    """Official website for a company name: search, score each candidate, and confirm only a
    high-confidence match (`signals["candidates"]` lists every scored candidate)."""
    data = ResearchInput(
        company_name=company_name, company_key=company_key(company_name), city=city,
        country=country, supplied_url=None, business_domain=None,
    )  # fmt: skip
    return resolve_website(data, fetcher, confirm_threshold=confirm_threshold, search=search)


def score_page(data: ResearchInput, page: FetchResult, source: str) -> WebsiteResult:
    facts = extract(page.text(), page.final_url)
    final_host = _host(page.final_url)
    text_lower = facts.text.casefold()

    parked = any(marker in text_lower[:20_000] for marker in PARKED_MARKERS) or any(
        final_host == h or final_host.endswith("." + h) for h in PARKING_HOSTS
    )
    signals: dict[str, Any] = {"final_host": final_host, "source": source}
    if page.redirects and _registrable(final_host) != _registrable(_host(page.url)):
        signals["redirected_from"] = _host(page.url)
    if parked:
        signals["parked"] = True
        return WebsiteResult(
            "rejected", None, 0.0, source, signals, page, facts, gap="Domain is parked or for sale"
        )

    key = data.company_key or ""
    names = facts.site_names
    name_score = max(
        (fuzz.token_set_ratio(key, company_key(n) or "") / 100 for n in names), default=0.0
    ) if key else 0.0  # fmt: skip
    distinctive = [t for t in key.split() if t not in GENERIC_TOKENS] or key.split()
    if distinctive and key:
        phrase_hit = key in _norm(text_lower)
        token_share = sum(1 for t in distinctive if re.search(rf"\b{re.escape(t)}\b", text_lower))
        text_score = 1.0 if phrase_hit else token_share / len(distinctive)
    else:
        text_score = 0.0
    label = _compact(_registrable(final_host).split(".")[0])
    domain_score = (
        fuzz.partial_ratio(label, _compact(key)) / 100 if key and len(label) >= 4 else 0.0
    )
    provenance = 1.0 if source in ("supplied", "email") else 0.0

    # Distinctive tokens must appear somewhere; a generic-name match alone is not proof.
    if distinctive and text_score == 0.0 and domain_score < 0.8:
        name_score = min(name_score, 0.5)

    confidence = (
        WEIGHTS["name"] * name_score
        + WEIGHTS["text"] * text_score
        + WEIGHTS["domain"] * domain_score
        + WEIGHTS["provenance"] * provenance
    )
    if data.city and data.city.casefold() in text_lower:
        signals["city_on_page"] = True
        confidence += 0.05
    if not key:
        signals["no_company_name"] = True
        confidence = min(confidence, 0.6)  # nothing to match against: a human decides
    signals.update(
        name=round(name_score, 2),
        text=round(text_score, 2),
        domain=round(domain_score, 2),
        site_name=names[0][:120] if names else None,
    )
    return WebsiteResult(
        "review", page.final_url, round(min(confidence, 1.0), 3), source, signals, page, facts
    )


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


_TWO_PART_SUFFIXES = ("co.uk", "org.uk", "co.in", "net.in", "org.in", "com.au", "co.nz",
                      "com.sg", "co.za", "com.hk")  # fmt: skip


def _registrable(host: str) -> str:
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in _TWO_PART_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())
