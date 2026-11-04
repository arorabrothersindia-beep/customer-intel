"""How pipeline output compares with the golden set. Pure functions: no network, no database.

- Website: right if the resolved host is the expected one (or a subdomain of it, either way).
- Social: precision and recall over (platform, handle) pairs, as the app parses profile URLs.
- Facts: an expected fact is found if a claim with a verbatim quote matches it by fuzzy text,
  or by the jewellery flags the app derives from the same claims (app.research.jewelry).
  A fact may also name a flag directly: "lab_grown", "business_model=wholesale".
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from rapidfuzz import fuzz, utils

from app.research.company_profile import SNIPPET_CHARS
from app.research.jewelry import JewelryProfile, jewelry_profile
from app.research.profile_types import Evidenced
from app.social.urls import parse_profile

FUZZY_THRESHOLD = 80.0  # rapidfuzz token_set_ratio, 0-100

ClaimStatus = Literal["verified", "inferred", "unverified"]
WebsiteVerdict = Literal["correct", "review", "wrong", "missed"]

# Flags the app finds by keyword (jewelry._TOPICS); a free-text fact naming one of these
# topics ("bridal focus") is found when the profile has that flag.
TOPICS = (
    "bridal",
    "loose_diamonds",
    "lab_grown",
    "natural_diamonds",
    "fine_jewelry",
    "watches",
    "wholesale",
    "retail",
    "b2b_terms",
    "store_count",
)
LIST_FLAGS = (*TOPICS, "brands", "signals", "price")
VALUE_FLAGS: dict[str, tuple[str, ...]] = {
    "diamond_type": ("lab_grown", "natural", "both"),
    "business_model": ("wholesale", "retail", "both"),
    "price_tier": ("budget", "mid", "luxury"),
}


# --- Website ----------------------------------------------------------------------------------


def site_host(url: str) -> str:
    return (urlsplit(url.strip()).hostname or "").casefold().removeprefix("www.")


def same_website(expected: str, found: str) -> bool:
    a, b = site_host(expected), site_host(found)
    return bool(a and b) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def website_verdict(expected: str | None, outcome: str, found: str | None) -> WebsiteVerdict:
    """correct: the right site confirmed, or no site for a company that has none.
    review: the right site, waiting for a person. wrong: another site. missed: none found."""
    if expected is None:
        return "correct" if found is None else "wrong"
    if found is None:
        return "missed"
    if not same_website(expected, found):
        return "wrong"
    return "correct" if outcome == "confirmed" else "review"


def rejected_hit(not_website: Iterable[str], outcome: str, found: str | None) -> bool:
    """A site a person ruled out was confirmed again (D73): the mistake Review exists to catch."""
    return (
        outcome == "confirmed"
        and found is not None
        and any(same_website(url, found) for url in not_website)
    )


# --- Social profiles --------------------------------------------------------------------------


def profile_key(url: str) -> tuple[str, str] | None:
    ref = parse_profile(url)
    return None if ref is None else (ref.platform, ref.handle.casefold())


@dataclass(frozen=True, slots=True)
class SetScore:
    hits: int
    found: int
    expected: int

    @property
    def precision(self) -> float | None:
        return self.hits / self.found if self.found else None

    @property
    def recall(self) -> float | None:
        return self.hits / self.expected if self.expected else None

    def __add__(self, other: "SetScore") -> "SetScore":
        return SetScore(
            self.hits + other.hits, self.found + other.found, self.expected + other.expected
        )


def social_score(expected: Iterable[str], found: Iterable[str]) -> SetScore:
    want = {k for k in map(profile_key, expected) if k is not None}
    got = {k for k in map(profile_key, found) if k is not None}
    return SetScore(len(want & got), len(got), len(want))


def social_false_accepts(not_social: Iterable[str], found: Iterable[str]) -> int:
    """Accepted profiles a person rejected in Review (D73)."""
    wrong = {k for k in map(profile_key, not_social) if k is not None}
    return len(wrong & {k for k in map(profile_key, found) if k is not None})


# --- Facts ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FoundClaim:
    """A claim as the analysis step stores it; `quotes` holds only quotes found verbatim."""

    field: str
    text: str
    status: ClaimStatus
    quotes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FactMatch:
    fact: str
    status: Literal["verified", "inferred"] | None  # the weakest status needed to find it
    how: Literal["text", "flag"] | None
    score: float  # best fuzzy score seen, 0-100

    @property
    def found(self) -> bool:
        return self.status is not None


def parse_flag(fact: str) -> tuple[str, str | None] | None:
    """("lab_grown", None) or ("business_model", "wholesale") if the fact names a flag."""
    text = fact.strip().casefold()
    if "=" in text:
        key, _, value = (part.strip() for part in text.partition("="))
        return (key, value) if key in VALUE_FLAGS else None
    return (text, None) if text in LIST_FLAGS else None


def fact_problem(fact: str) -> str | None:
    """Why a golden fact cannot be scored, or None."""
    text = fact.strip().casefold()
    if "=" in text:
        key, _, value = (part.strip() for part in text.partition("="))
        if key not in VALUE_FLAGS:
            return f"flag must be one of {', '.join(VALUE_FLAGS)}"
        if value not in VALUE_FLAGS[key]:
            return f"{key} must be one of {', '.join(VALUE_FLAGS[key])}"
    if len(text) < 3:
        return "too short to match"
    return None


def fact_topics(fact: str) -> set[str]:
    """Jewellery topics the app's own keyword rules see in the fact's wording."""
    item = Evidenced(value=fact, status="verified", source_url=None, snippet=None)
    profile = jewelry_profile([("other", item)])
    return {topic for topic in TOPICS if getattr(profile, topic)}


def profile_of(claims: Iterable[FoundClaim]) -> JewelryProfile:
    """The jewellery view build_profile derives from these claims (quoted ones only)."""
    items: list[tuple[str, Evidenced]] = []
    for claim in claims:
        if not claim.quotes or claim.status == "unverified":
            continue
        snippet = claim.quotes[0][:SNIPPET_CHARS]
        items.append(
            (
                claim.field,
                Evidenced(value=claim.text, status=claim.status, source_url=None, snippet=snippet),
            )
        )
    return jewelry_profile(items)


def flag_holds(profile: JewelryProfile, key: str, value: str | None) -> bool:
    if value is None:
        return bool(getattr(profile, key))
    return getattr(profile, key) == value


def text_score(fact: str, claim: FoundClaim) -> float:
    return max(
        fuzz.token_set_ratio(fact, text, processor=utils.default_process)
        for text in (claim.text, *claim.quotes)
    )


def match_fact(fact: str, claims: list[FoundClaim]) -> FactMatch:
    """Found with verified claims alone, else with inferred ones added, else not found."""
    flag = parse_flag(fact)
    topics = set[str]() if flag else fact_topics(fact)
    best = 0.0
    passes: tuple[tuple[Literal["verified", "inferred"], set[str]], ...] = (
        ("verified", {"verified"}),
        ("inferred", {"verified", "inferred"}),
    )
    for status, allowed in passes:
        pool = [c for c in claims if c.status in allowed and c.quotes]
        profile = profile_of(pool)
        if flag is not None:
            if flag_holds(profile, *flag):
                return FactMatch(fact, status, "flag", 100.0)
            continue
        score = max((text_score(fact, c) for c in pool), default=0.0)
        best = max(best, score)
        if score >= FUZZY_THRESHOLD:
            return FactMatch(fact, status, "text", score)
        if topics and all(getattr(profile, t) for t in topics):
            return FactMatch(fact, status, "flag", score)
    return FactMatch(fact, None, None, best)


# --- Model calls ------------------------------------------------------------------------------


@dataclass
class CallStats:
    calls: int = 0
    ok: int = 0
    invalid: int = 0
    refused: int = 0
    error: int = 0
    cost_inr: Decimal = Decimal(0)
    latency_ms: int = 0

    def add(self, status: str, cost_inr: Decimal, latency_ms: int) -> None:
        self.calls += 1
        if status == "ok":
            self.ok += 1
        elif status == "invalid":
            self.invalid += 1
        elif status == "refused":
            self.refused += 1
        else:
            self.error += 1
        self.cost_inr += cost_inr
        self.latency_ms += latency_ms

    @property
    def json_valid_rate(self) -> float | None:
        """Share of answers that validated against the schema (errors and refusals aside)."""
        answered = self.ok + self.invalid
        return self.ok / answered if answered else None


def ratio(part: int, whole: int) -> float | None:
    return part / whole if whole else None
