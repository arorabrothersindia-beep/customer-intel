"""Social profile discovery from the customer's own website (FR-7) and match scoring (FR-8).

Profiles are only ever found through links on the customer's confirmed site; no platform is
searched, and nothing about the customer's contacts is used. Scores (0-1):

  0.50  linked from the customer's confirmed website (the strongest proof, per the PRD)
 +0.20  listed in the site's own JSON-LD sameAs
 +0.15  otherwise placed where sites put their own profiles: header, footer, nav, social block,
        contact/about page, rel=me, or an embedded page feed
 +0.05  linked from more than one page
 +0.20  scaled by how closely the handle matches the company or trading name, the business
        email domain, or the confirmed website's domain

Caps: a designer/agency credit ("Website designed by ...") or a recognizably personal account
is rejected; several different handles for one platform cap each at review (0.84). Handles that
differ only in punctuation or case ("1800-loose-diamonds", "1800loosediamonds") are one profile.
Thresholds (PRD, proposed): accept >= 0.85, review 0.5-0.85, reject < 0.5.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from app.crawl.extract import PageFacts
from app.research.website import GENERIC_TOKENS
from app.social.urls import ProfileRef, parse_profile

ACCEPT_AT = 0.85
REVIEW_AT = 0.5
# A named handle this unlike the company's names is someone else's account (D73: every one of
# the trade-show, event and partner accounts rejected in Review scored 0.32-0.43).
UNLIKE_NAME = 0.5
_TRADE_WORDS = re.compile("|".join(sorted((t for t in GENERIC_TOKENS if len(t) >= 3), key=len,
                                          reverse=True)))  # fmt: skip

PageKind = Literal["home", "contact"]
Via = Literal["same_as", "placement", "contact_page", "embed", "body"]
Status = Literal["accepted", "review", "rejected"]

_OWN_REGIONS = {"header", "footer", "nav", "social"}
_CREDIT = re.compile(
    r"\b(designed|developed|powered|built|created|made|hosted|maintained|crafted|website|site)"
    r"(\s+\w+){0,2}\s+by\b",
    re.I,
)
_CONTACT_HINT = re.compile(
    r"contact|about|reach|connect|find[-_ ]?us|store[-_ ]?locator|locations|visit", re.I
)
MAX_CONTACT_PAGES = 2


@dataclass(frozen=True, slots=True)
class Sighting:
    ref: ProfileRef
    page_url: str
    page_kind: PageKind
    via: Via
    credit: bool = False


@dataclass
class Candidate:
    ref: ProfileRef
    score: float
    status: Status
    discovered_via: Via
    signals: dict[str, Any] = field(default_factory=dict[str, Any])


def sightings_from_page(facts: PageFacts, page_url: str, page_kind: PageKind) -> list[Sighting]:
    found: list[Sighting] = []
    for url in facts.same_as:
        if ref := parse_profile(url):
            found.append(Sighting(ref, page_url, page_kind, "same_as"))
    for link in facts.links:
        ref = parse_profile(link.url)
        if ref is None:
            continue
        credit = bool(_CREDIT.search(f"{link.context} {link.text}"))
        if link.embed:
            via: Via = "embed"
        elif link.region in _OWN_REGIONS:
            via = "placement"
        elif page_kind == "contact":
            via = "contact_page"
        else:
            via = "body"
        found.append(Sighting(ref, page_url, page_kind, via, credit))
    return found


def contact_pages(facts: PageFacts, site_url: str) -> list[str]:
    """Up to two same-site contact/about pages linked from the homepage."""
    site_host = (urlsplit(site_url).hostname or "").removeprefix("www.")
    pages: list[str] = []
    for link in facts.links:
        parts = urlsplit(link.url)
        host = (parts.hostname or "").removeprefix("www.")
        if host != site_host or parts.scheme not in ("http", "https") or link.embed:
            continue
        if not (_CONTACT_HINT.search(parts.path) or _CONTACT_HINT.search(link.text)):
            continue
        clean = f"{parts.scheme}://{parts.netloc}{parts.path}"
        if clean.rstrip("/") != site_url.rstrip("/") and clean not in pages:
            pages.append(clean)
        if len(pages) >= MAX_CONTACT_PAGES:
            break
    return pages


_VIA_RANK: dict[Via, int] = {"same_as": 4, "placement": 3, "embed": 3, "contact_page": 2, "body": 1}


def score_candidates(
    sightings: list[Sighting],
    *,
    company_key: str | None,
    domain: str | None,
    site: str | None = None,
    names: tuple[str | None, ...] = (),
) -> list[Candidate]:
    """`site` is the confirmed website (its domain is the name the business trades online
    under, e.g. traxnyc.com for "A & S Jewelry"); `names` are other names it uses."""
    by_profile: dict[tuple[str, str], list[Sighting]] = defaultdict(list)
    for sighting in sightings:
        by_profile[(sighting.ref.platform, compact_handle(sighting.ref.handle))].append(sighting)
    site_label = domain_label(site)

    # Competing handles: only those placed where sites put their own profiles. A press mention
    # in the body or a designer credit does not cast doubt on the footer profile.
    handles_per_platform: dict[str, set[str]] = defaultdict(set)
    for (platform, handle), seen in by_profile.items():
        own = [s for s in seen if not s.credit and _VIA_RANK[s.via] >= _VIA_RANK["contact_page"]]
        if own and not seen[0].ref.personal:
            handles_per_platform[platform].add(handle)

    candidates: list[Candidate] = []
    for (platform, _key), seen in by_profile.items():
        # Spelling variants of one handle: keep the one the site presents most prominently.
        ref = max(seen, key=lambda s: _VIA_RANK[s.via]).ref
        handle = ref.handle
        best_via: Via = max((s.via for s in seen), key=lambda v: _VIA_RANK[v])
        pages = {s.page_url for s in seen}
        similarity = _similarity(handle, (company_key, *names), (domain, site_label))
        signals: dict[str, Any] = {
            "via": sorted({s.via for s in seen}),
            "pages": len(pages),
            "handle_similarity": round(similarity, 2),
        }
        score = 0.5
        if best_via == "same_as":
            score += 0.20
        elif best_via in ("placement", "embed", "contact_page"):
            score += 0.15
        if len(pages) > 1:
            score += 0.05
        if similarity >= 0.6:
            score += 0.20 * similarity

        if all(s.credit for s in seen):
            signals["credit_link"] = True
            score = 0.0
        if ref.personal:
            signals["personal_account"] = True
            score = 0.0
        competing = len(handles_per_platform[platform]) > 1
        if competing and score > 0:
            signals["multiple_candidates"] = sorted(handles_per_platform[platform])
            score = min(score, ACCEPT_AT - 0.01)
        named = not handle.startswith(("id:", "channel:"))
        if named and similarity < UNLIKE_NAME and score > 0:
            if competing:
                # Beside the company's own profile, an unrelated handle is a partner, a trade
                # show or a supplier the site links to: not theirs.
                signals["unrelated_handle"] = True
                score = min(score, REVIEW_AT - 0.01)
            else:
                # The only profile, but its name says nothing: a person confirms it.
                signals["handle_unlike_name"] = True
                score = min(score, ACCEPT_AT - 0.01)

        score = round(min(score, 1.0), 3)
        status: Status = (
            "accepted" if score >= ACCEPT_AT else "review" if score >= REVIEW_AT else "rejected"
        )
        candidates.append(Candidate(ref, score, status, best_via, signals))
    return sorted(candidates, key=lambda c: (c.ref.platform, -c.score))


def compact_handle(handle: str) -> str:
    """The handle without punctuation or case; numeric ids stay as they are."""
    if handle.startswith(("id:", "channel:")):
        return handle
    return re.sub(r"[^a-z0-9]", "", handle.split("/")[-1].lower()) or handle


def domain_label(url: str | None) -> str | None:
    """The name part of a website's host: https://www.traxnyc.com/ -> traxnyc."""
    host = (urlsplit(url).hostname or "") if url and "//" in url else (url or "")
    host = host.lower().removeprefix("www.")
    return host.split(".")[0] if host else None


def name_similarity(
    text: str, names: tuple[str | None, ...], domains: tuple[str | None, ...]
) -> float:
    """How closely a handle or profile title matches the company's names or domains, 0-1."""
    compact = re.sub(r"[^a-z0-9]", "", text.split("/")[-1].lower())
    if len(compact) < 4:
        return 0.0
    targets = [re.sub(r"[^a-z0-9]", "", name.lower()) for name in names if name]
    targets += [re.sub(r"[^a-z0-9]", "", d.lower().split(".")[0]) for d in domains if d]
    scores = [fuzz.partial_ratio(compact, target) / 100 for target in targets if len(target) >= 4]
    return max(scores, default=0.0)


def _similarity(
    handle: str, names: tuple[str | None, ...], domains: tuple[str | None, ...]
) -> float:
    if handle.startswith(("id:", "channel:")):
        return 0.0  # numeric ids say nothing about the name
    compact = re.sub(r"[^a-z0-9]", "", handle.split("/")[-1].lower())
    if len(_TRADE_WORDS.sub("", compact)) < 3:
        return 0.0  # "diamonds", "finejewelry": trade words name nobody in particular
    return name_similarity(handle, names, domains)
