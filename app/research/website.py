"""Website resolution (F4, FR-6): find the customer's site and decide how sure we are."""

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from app.crawl.extract import PageFacts, extract
from app.crawl.fetcher import FetchError, FetchResult, PageFetcher
from app.intake.normalize import company_key, is_listing_host
from app.pii.vault import MatchHints
from app.research.inputs import ResearchInput
from app.research.search import SearchCall, SearchError, WebSearch, query_for, website_candidates

Outcome = Literal["confirmed", "review", "rejected", "missing"]

# Words too common in this trade to identify a company on their own.
GENERIC_TOKENS = frozenset(
    {"jewellers", "jewelers", "jewellery", "jewelry", "jewels", "jewel", "diamonds", "diamond",
     "gems", "gem", "gold", "silver", "and", "co", "company", "group", "store", "shop", "the",
     "of", "india", "usa", "uk", "international", "exports", "export", "imports", "trading",
     "traders", "enterprises", "creations", "designs", "fine", "inc", "llc", "ltd", "corp",
     "limited", "pvt", "private", "wholesale", "wholesalers", "manufacturers", "manufacturing",
     "mfg", "design", "nyc", "ny", "new", "york"}
)  # fmt: skip

# Every customer here is in the jewellery trade: a site that never mentions it is not theirs to
# confirm without a person (D73: "Andy Stern's Office Furniture" for "A Stern Diamonds").
TRADE_WORDS = re.compile(
    r"\b(?:jewel\w*|diamond\w*|gold|gems?|gemstones?|rings?|bridal|engagement|wedding|bands?|"
    r"pearls?|platinum|silver|carats?|watch(?:es)?|earrings?|necklaces?|bracelets?|pendants?)\b",
    re.I,
)
NEAR_SPELLING = 88  # a page word this close to a long distinctive word counts ("benjamin")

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
# The customer's own website or email domain spelling its distinctive name is enough for a person
# to look, whatever the homepage title says (D73: "Compare The Diamond" at diamondgeezer.test).
OWN_DOMAIN_FLOOR = 0.55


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
    """(url, source) pairs to try, most trustworthy first. A Facebook page or a directory
    listing in the website column is not a website and is skipped (D73)."""
    found: dict[str, str] = {}
    if data.supplied_url and not is_listing_host(urlsplit(data.supplied_url).hostname):
        found.setdefault(data.supplied_url, "supplied")
        parts = urlsplit(data.supplied_url)
        if parts.hostname and not parts.hostname.startswith("www."):
            found.setdefault(f"{parts.scheme}://www.{parts.hostname}{parts.path}", "supplied")
    if data.business_domain and not is_listing_host(data.business_domain):
        found.setdefault(f"https://{data.business_domain}", "email")
        found.setdefault(f"https://www.{data.business_domain}", "email")
    # Plain-http fallback for small sites without TLS, tried last.
    for url, source in list(found.items()):
        if url.startswith("https://"):
            found.setdefault("http://" + url.removeprefix("https://"), source)
    return list(found.items())


def _search_candidates(
    data: ResearchInput, search: WebSearch, terms: str | None, query: str | None = None
) -> tuple[list[tuple[str, str]], list[SearchCall], str | None]:
    """Addresses a web search proposes for the company name and place, with the call made."""
    if not data.company_name:
        return [], [], "No website, business email or company name to search for"
    query = query or query_for(
        data.company_name, data.city, data.country, region=data.region, terms=terms
    )
    try:
        hits, call = search.search(query, country=data.country)
    except SearchError:
        failed = SearchCall(search.name, 0, Decimal(0), 0, "error", "unavailable")
        return [], [failed], "Website search failed; add the website in Review"
    urls = website_candidates(hits)
    if not urls:
        return [], [*call.prior, call], "Website search found no site of its own for this company"
    return [(url, "search") for url in urls], [*call.prior, call], None


def second_query(data: ResearchInput) -> str | None:
    """A second search when the first confirmed nothing (D73): the company's distinctive words
    and its place, without the trade words that pull in directories and big retailers. Not for
    a name of initials ("A & M" -> "am"): searched alone they find radio stations."""
    words = distinctive(data.company_key or "")
    if not strong(words):
        return None
    return query_for(" ".join(words), data.city, data.country, region=data.region)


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
        found = _resolve(data, fetcher, options, confirm_threshold, hints, review_floor)
        # A supplied site that is parked or never answers is not the end (D73): search too,
        # and keep the supplied one for Review only if nothing better turns up.
        supplied_dead = found.source == "supplied" and found.confidence == 0.0
        if found.outcome == "confirmed" or (found.source == "supplied" and not supplied_dead):
            return _finish(found, review_floor)
    searches: list[SearchCall] = []
    if search is not None:
        search_options, searches, gap = _search_candidates(data, search, terms)
        by_search = (
            _resolve(data, fetcher, search_options, confirm_threshold, hints, review_floor)
            if search_options
            else None
        )
        search_failed = any(call.status == "error" for call in searches)
        if (
            not search_failed
            and (by_search is None or by_search.outcome != "confirmed")
            and (alt := second_query(data))
        ):
            more, calls, _ = _search_candidates(data, search, None, query=alt)
            searches = [*searches, *calls]
            fresh = [o for o in more if o not in search_options]
            if fresh:
                second = _resolve(data, fetcher, fresh, confirm_threshold, hints, review_floor)
                if by_search is None or _better(second, by_search):
                    by_search = second
                search_options = [*search_options, *fresh]
        if by_search is not None:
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
        elif found.source == "supplied":
            found.searches = searches
            return _finish(found, review_floor)
    if found is None:
        return WebsiteResult(
            "missing", None, 0.0, None, gap="No website or business email domain to start from"
        )
    found.searches = searches
    return _finish(found, review_floor)


def _better(a: WebsiteResult, b: WebsiteResult) -> bool:
    """Confirmed beats review; then the higher score."""
    rank = {"confirmed": 2, "review": 1}
    return (rank.get(a.outcome, 0), a.confidence) > (rank.get(b.outcome, 0), b.confidence)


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
    review_floor: float = REVIEW_FLOOR,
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
        _settle(result, confirm_threshold)
        if best is None or _better(result, best):
            best = result
        # A parked supplied or email domain settles it; a parked search result is just skipped.
        if result.outcome == "confirmed" or (result.outcome == "rejected" and source != "search"):
            break

    if best is None:
        supplied = any(source == "supplied" for _, source in options)
        reasons = ", ".join(sorted({a["error"] for a in attempts}))
        refused = next(
            (a["url"] for a in attempts if a["error"] in ("HTTP 401", "HTTP 403", "HTTP 429")),
            None,
        )
        if refused is not None and options[0][1] in ("email", "supplied"):
            # The site is there but turns robots away (a "verify you are human" check). A site
            # the customer's own record or email names is kept for a person to confirm, never
            # swapped for a search hit: Weston Jewelers' own site refused Culet and a locked
            # page of another Weston was offered instead (D134).
            whose = "The business email's website" if options[0][1] == "email" else "Their website"
            return WebsiteResult(
                "review", refused, review_floor, options[0][1], {"refused_bots": True},
                gap=f"{whose} blocks automated visits; confirm it in Review",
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
    best.signals["candidates"] = sorted(scored, key=lambda c: -float(c["confidence"]))
    return best


def _settle(result: WebsiteResult, confirm_threshold: float) -> None:
    """Confirm only on two kinds of evidence (D73). A search hit needs, besides its name and
    domain, something tying it to this customer's place (the city, the phone or the postcode on
    the page) and a mention of the jewellery trade. Without them a namesake could auto-confirm.
    """
    if result.outcome == "rejected":
        return
    result.outcome = "confirmed" if result.confidence >= confirm_threshold else "review"
    if result.outcome == "confirmed" and result.source == "search":
        if not result.signals.get("located"):
            result.outcome = "review"
            result.signals["needs_location"] = True
        elif not result.signals.get("trade"):
            result.outcome = "review"
            result.signals["off_trade"] = True


def settle_page(
    data: ResearchInput,
    page: FetchResult,
    source: str,
    hints: MatchHints | None,
    *,
    confirm_threshold: float,
) -> WebsiteResult:
    """Score one already-fetched page and decide it as a fresh resolution would: used to
    re-check earlier confirmations against today's rules (out-1)."""
    result = score_page(data, page, source, hints)
    _settle(result, confirm_threshold)
    return result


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
    # One comparison form for the name and the page (D73): ASCII, "&" as "and", words only.
    # The page's own names (title, og:site_name, JSON-LD) are part of what it says.
    page_plain = f" {join_letters(plain(' '.join([*facts.site_names, facts.text])))} "

    parked = any(marker in text_lower[:20_000] for marker in PARKED_MARKERS) or any(
        final_host == h or final_host.endswith("." + h) for h in PARKING_HOSTS
    )
    signals: dict[str, Any] = {"final_host": final_host, "source": source}
    if page.redirects and registrable(final_host) != registrable(_host(page.url)):
        signals["redirected_from"] = _host(page.url)
    if parked:
        signals["parked"] = True
        return WebsiteResult(
            "rejected", None, 0.0, source, signals, page, facts, gap="Domain is parked or for sale"
        )

    key = join_letters(data.company_key or "")
    names = facts.site_names
    distinct = distinctive(key)
    # The namesake guards (D73) are for search hits. A site the customer gave us, or their
    # email's domain, is theirs unless the page says otherwise (D75).
    strict = source == "search"
    name_score = (
        max((_name_score(key, distinct, n, strict=strict) for n in names), default=0.0)
        if key
        else 0.0
    )
    if key and not distinct:
        signals["generic_name"] = True  # every word is a trade word: never enough on its own
    if key and any(_is_acronym(key, n) for n in names):
        name_score = max(name_score, ACRONYM_SCORE)
        signals["acronym"] = True
    words = distinct or key.split()
    if words and key:
        phrase_hit = f" {key} " in page_plain
        page_words = set(page_plain.split())
        token_share = sum(1 for t in words if _on_page(t, page_plain, page_words))
        text_score = 1.0 if phrase_hit else token_share / len(words)
    else:
        text_score = 0.0
    label = _compact(registrable(final_host).split(".")[0])
    domain_score = (
        fuzz.partial_ratio(label, _compact(key)) / 100 if key and len(label) >= 4 else 0.0
    )
    if distinct and not any(_in_label(t, label) for t in distinct):
        # "diamonds.com" for "Smith Diamonds": the domain shares only a trade word.
        domain_score = min(domain_score, 0.5)
    provenance = 1.0 if source in ("supplied", "email") else 0.0

    # Distinctive tokens must appear somewhere; a generic-name match alone is not proof.
    if distinct and text_score == 0.0 and domain_score < 0.8:
        name_score = min(name_score, 0.5)

    confidence = (
        WEIGHTS["name"] * name_score
        + WEIGHTS["text"] * text_score
        + WEIGHTS["domain"] * domain_score
        + WEIGHTS["provenance"] * provenance
    )
    if provenance and distinct and domain_score >= 0.8:
        confidence = max(confidence, OWN_DOMAIN_FLOOR)
    evidence: list[str] = []
    city = plain(data.city or "")
    if city and f" {city} " in page_plain:
        signals["city_on_page"] = True
        confidence += BONUS["city"]
        evidence.append("city appears on the site")
    if data.region and re.search(rf"\b{re.escape(data.region.upper())}\b", facts.text):
        signals["region_on_page"] = True  # corroborates the place; no score of its own
        evidence.append("state or province appears on the site")
    if hints and hints.phone_digits and _phone_on_page(hints.phone_digits, html):
        signals["phone_on_page"] = True  # whether, never the number itself
        confidence += BONUS["phone"]
        evidence.append("phone number on file appears on the site")
    if hints and hints.postcode and _postcode_on_page(hints.postcode, text_lower):
        signals["postcode_on_page"] = True
        confidence += BONUS["postcode"]
        evidence.append("ZIP/postcode on file appears on the site")
    if TRADE_WORDS.search(page_plain[:60_000]):
        signals["trade"] = True
    # The state alone does not place a company: "NY" is on every New York site (D73).
    if any(signals.get(k) for k in ("city_on_page", "phone_on_page", "postcode_on_page")):
        signals["located"] = True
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


def plain(text: str) -> str:
    """'Café & Co.' -> 'cafe and co': the form names and page text are compared in."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", ascii_text.casefold().replace("&", " and ")).split())


def join_letters(text: str) -> str:
    """Runs of single letters become one word, across "and": 'a and d diamonds' -> 'ad diamonds'.
    So "A&D", "A & D" and "AD" all read the same."""
    out: list[str] = []
    run = ""
    tokens = text.split()
    for i, word in enumerate(tokens):
        if len(word) == 1 and word.isalpha():
            run += word
            continue
        if word == "and" and run and i + 1 < len(tokens) and len(tokens[i + 1]) == 1:
            continue
        if run:
            out.append(run)
            run = ""
        out.append(word)
    if run:
        out.append(run)
    return " ".join(out)


def distinctive(key: str) -> list[str]:
    """Words that can identify a company: trade words and stray single letters dropped."""
    return [t for t in join_letters(key).split() if t not in GENERIC_TOKENS and len(t) >= 2]


def strong(words: list[str]) -> bool:
    """Distinctive enough to find a company by: a real word, not just initials ("am", "abd")."""
    return any(len(w) >= 5 for w in words) or sum(map(len, words)) >= 7


def _name_score(key: str, distinct: list[str], site_name: str, *, strict: bool = True) -> float:
    """How well a site's own name matches, on distinctive words only (D73): "Diamonds" is not a
    match for "Smith Diamonds" just because one name holds the other's only word.

    A name of initials ("A & M" -> "am") has to match the site's whole distinctive name: "AM"
    is not "AM Radio Sports". Real words may sit inside a longer name ("Lamden Fine Jewelry").

    `strict=False` (a website on file or the business email's domain, D75): provenance already
    ties the site to the customer, so the name is compared leniently, as before D73: initials
    may sit inside the site's name ("A&M" in "A&M Custom Jewelry") and other words cost nothing."""
    other = join_letters(company_key(site_name) or "")
    if not distinct:
        return fuzz.token_set_ratio(key, other) / 100
    theirs = distinctive(other)
    if not theirs:
        return 0.0
    ours, their_text = " ".join(distinct), " ".join(theirs)
    if not strict:
        return max(fuzz.token_set_ratio(ours, their_text) / 100, 0.4)
    if not strong(distinct):
        # A title that does not hold the initials at all says nothing either way.
        return fuzz.ratio(ours, their_text) / 100 if set(distinct) & set(theirs) else 0.4
    contained = fuzz.token_set_ratio(ours, their_text) / 100
    if len(set(theirs) - set(distinct)) >= 2:
        # "Stern" inside "Andy Stern's Office Furniture": the site's name is mostly other words.
        return min(contained, (contained + fuzz.token_sort_ratio(ours, their_text) / 100) / 2)
    return contained


def _on_page(word: str, page_plain: str, page_words: set[str]) -> bool:
    """The word as a whole word on the page; a long one also as a near-spelling."""
    if f" {word} " in page_plain:
        return True
    if len(word) < 6:
        return False
    return any(
        abs(len(w) - len(word)) <= 2 and fuzz.ratio(word, w) >= NEAR_SPELLING for w in page_words
    )


def _in_label(word: str, label: str) -> bool:
    """The word is in the domain's name: exactly for initials, nearly for words ("benjamini"
    in "benjamincompany")."""
    if len(word) < 4:
        return word in label
    return fuzz.partial_ratio(word, label) >= 85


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
    # Only the separators people write between digits (D73): stray digits in scripts or
    # markup no longer line up into a match.
    pattern = r"[\s().+-]{0,3}".join(re.escape(d) for d in digits)
    return re.search(rf"(?<!\d){pattern}(?!\d)", html) is not None


def _postcode_on_page(postcode: str, text_lower: str) -> bool:
    code = re.escape(postcode.casefold())
    if not postcode.isdigit() and len(postcode) > 4:  # "M5V3L9" / "EC1N8DX" are written spaced
        code = rf"{re.escape(postcode[:-3].casefold())}\s?{re.escape(postcode[-3:].casefold())}"
    return re.search(rf"\b{code}\b", text_lower) is not None


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


_TWO_PART_SUFFIXES = ("co.uk", "org.uk", "ltd.uk", "plc.uk", "me.uk", "co.in", "net.in",
                      "org.in", "firm.in", "gen.in", "ind.in", "com.au", "net.au", "org.au",
                      "co.nz", "com.sg", "co.za", "com.hk", "com.br", "com.mx", "com.ar",
                      "co.jp", "com.cn", "com.tw", "co.kr", "com.tr", "co.il", "co.th", "com.my",
                      "com.ph", "co.id", "com.pk", "com.bd", "com.sa", "com.eg", "com.vn",
                      "com.cy")  # fmt: skip


def registrable(host: str) -> str:
    """The part of a host a business registers: shop.acme.co.uk -> acme.co.uk."""
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in _TWO_PART_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())
