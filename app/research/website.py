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
from app.pii.vault import MatchHints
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
# Bonuses for facts on file found on the page (checked on this server only, see MatchHints).
BONUS = {"phone": 0.15, "postcode": 0.05, "city": 0.05}
REVIEW_FLOOR = 0.5
ACRONYM_SCORE = 0.9  # "47 DDC" for "47th Diamond District Corp."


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
    data: ResearchInput, search: WebSearch, terms: str | None
) -> tuple[list[tuple[str, str]], list[SearchCall], str | None]:
    """Addresses a web search proposes for the company name and place, with the call made."""
    if not data.company_name:
        return [], [], "No website, business email or company name to search for"
    query = query_for(data.company_name, data.city, data.country, region=data.region, terms=terms)
    try:
        hits, call = search.search(query, country=data.country)
    except SearchError:
        failed = SearchCall(search.name, 0, Decimal(0), 0, "error", "unavailable")
        return [], [failed], "Website search failed; add the website in Review"
    urls = website_candidates(hits)
    if not urls:
        return [], [*call.prior, call], "Website search found no site of its own for this company"
    return [(url, "search") for url in urls], [*call.prior, call], None


def resolve_website(
    data: ResearchInput,
    fetcher: PageFetcher,
    *,
    confirm_threshold: float,
    search: WebSearch | None = None,
    review_floor: float = REVIEW_FLOOR,
    hints: MatchHints | None = None,
    terms: str | None = None,
) -> WebsiteResult:
    """The supplied website, else the business email domain, else a web search.

    A search also runs when the email domain is not confirmed, and the better match wins.
    Below `review_floor` nothing is kept: the customer is researched from ERP facts alone.
    """
    found: WebsiteResult | None = None
    options = candidates(data)
    if options:
        found = _resolve(data, fetcher, options, confirm_threshold, hints)
        if found.outcome == "confirmed" or found.source == "supplied":
            return _finish(found, review_floor)
    searches: list[SearchCall] = []
    if search is not None:
        search_options, searches, gap = _search_candidates(data, search, terms)
        if search_options:
            by_search = _resolve(data, fetcher, search_options, confirm_threshold, hints)
            # The business email's own domain is strong evidence: a search hit replaces it only
            # when confirmed, or when the domain itself is unusable (a namesake blog scored
            # 0.75 against a jeweller's redirected domain at 0.52 on the synthetic run).
            domain_usable = (
                found is not None
                and found.outcome == "review"
                and (found.confidence >= review_floor)
            )
            if (
                found is None
                or by_search.outcome == "confirmed"
                or (not domain_usable and by_search.confidence > found.confidence)
            ):
                by_search.attempts = [*(found.attempts if found else []), *by_search.attempts]
                found = by_search
        elif found is None:
            return WebsiteResult("missing", None, 0.0, None, gap=gap, searches=searches)
    if found is None:
        return WebsiteResult(
            "missing", None, 0.0, None, gap="No website or business email domain to start from"
        )
    found.searches = searches
    return _finish(found, review_floor)


def _finish(found: WebsiteResult, review_floor: float) -> WebsiteResult:
    if found.source == "search" and (found.outcome == "rejected" or found.url is None):
        # Nothing usable among the search results: carry on from ERP facts alone.
        found.outcome, found.url = "missing", None
        found.gap = found.gap or "Website search found no matching site"
    elif (
        found.outcome == "review" and found.source != "supplied" and found.confidence < review_floor
    ):
        found.signals["below_floor"] = {"url": found.url, "confidence": found.confidence}
        found.outcome, found.url = "missing", None
        found.gap = "No website matched the company well enough; the brief uses ERP facts only"
    found.signals["method"] = found.source
    return found


def _resolve(
    data: ResearchInput,
    fetcher: PageFetcher,
    options: list[tuple[str, str]],
    confirm_threshold: float,
    hints: MatchHints | None = None,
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
        result = score_page(data, page, source, hints)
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
        refused = next(
            (a["url"] for a in attempts if a["error"] in ("HTTP 401", "HTTP 403", "HTTP 429")),
            None,
        )
        if refused is not None and options[0][1] == "email":
            return WebsiteResult(
                "review", refused, REVIEW_FLOOR, "email", {"refused_bots": True},
                gap="The business email's website blocks automated visits; confirm it in Review",
                attempts=attempts,
            )  # fmt: skip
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


def score_page(
    data: ResearchInput, page: FetchResult, source: str, hints: MatchHints | None = None
) -> WebsiteResult:
    html = page.text()
    facts = extract(html, page.final_url)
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
    if key and any(_is_acronym(key, n) for n in names):
        name_score = max(name_score, ACRONYM_SCORE)
        signals["acronym"] = True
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
    evidence: list[str] = []
    if data.city and data.city.casefold() in text_lower:
        signals["city_on_page"] = True
        confidence += BONUS["city"]
        evidence.append("city appears on the site")
    if hints and hints.phone_digits and _phone_on_page(hints.phone_digits, html):
        signals["phone_on_page"] = True  # whether, never the number itself
        confidence += BONUS["phone"]
        evidence.append("phone number on file appears on the site")
    if hints and hints.postcode and _postcode_on_page(hints.postcode, text_lower):
        signals["postcode_on_page"] = True
        confidence += BONUS["postcode"]
        evidence.append("ZIP/postcode on file appears on the site")
    if not key:
        signals["no_company_name"] = True
        confidence = min(confidence, 0.6)  # nothing to match against: a human decides
    if name_score >= 0.8:
        evidence.insert(0, "site name matches the company name")
    if text_score >= 0.99:
        evidence.append("company name appears in the page text")
    if domain_score >= 0.8:
        evidence.append("domain spells the company name")
    if provenance:
        evidence.append(
            "website on file" if source == "supplied" else "domain of the business email"
        )
    signals.update(
        name=round(name_score, 2),
        text=round(text_score, 2),
        domain=round(domain_score, 2),
        site_name=names[0][:120] if names else None,
        evidence=evidence,
    )
    return WebsiteResult(
        "review", page.final_url, round(min(confidence, 1.0), 3), source, signals, page, facts
    )


def _initials(name: str) -> str:
    """'47th Diamond District Corp.' -> '47ddc': numbers kept, words by first letter."""
    out: list[str] = []
    for token in re.findall(r"[A-Za-z0-9]+", name):
        digits = re.match(r"\d+", token)
        out.append(digits.group(0) if digits else token[0])
    return "".join(out).casefold()


def _is_acronym(key: str, site_name: str) -> bool:
    compact = _compact(key)
    if len(compact) < 3 or (" " in key.strip() and not any(c.isdigit() for c in compact)):
        return False  # plain multi-word names are matched by the fuzzy score
    initials = _initials(site_name)
    return compact in (initials, initials[:-1])  # with or without a trailing "Corp"/"Inc"


def _phone_on_page(digits: str, html: str) -> bool:
    """The number in any common layout: 212-221-4400, (212) 221 4400, +1.212.221.4400."""
    if len(digits) < 7:
        return False
    pattern = r"\D{0,3}".join(re.escape(d) for d in digits)
    return re.search(rf"(?<!\d){pattern}(?!\d)", html) is not None


def _postcode_on_page(postcode: str, text_lower: str) -> bool:
    code = re.escape(postcode.casefold())
    if not postcode.isdigit() and len(postcode) > 4:  # "M5V3L9" / "EC1N8DX" are written spaced
        code = rf"{re.escape(postcode[:-3].casefold())}\s?{re.escape(postcode[-3:].casefold())}"
    return re.search(rf"\b{code}\b", text_lower) is not None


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
