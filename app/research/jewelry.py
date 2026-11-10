"""Jewellery-trade view of a profile: what a lab-grown diamond supplier wants to know.

Built only from facts already checked against their sources (`Evidenced` items), by plain
keyword rules, so every flag points at the quote it rests on and the same facts always give the
same answer. No rule matching means "not found on their channels", never "no".
"""

import re
import statistics
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel

from app.research.profile_types import Evidenced

MAX_ITEMS = 5

PriceTier = Literal["budget", "mid", "luxury"]

# Trade topics a rep filters and scans by (D74): saved with the priority score as
# `priority_parts["trade"]`, shown as chips on the briefing and the customer list.
TRADE_TOPICS: dict[str, str] = {
    "lab_grown": "Lab-grown",
    "natural_diamonds": "Natural diamonds",
    "loose_diamonds": "Loose diamonds",
    "bridal": "Bridal",
    "fine_jewelry": "Fine jewellery",
    "watches": "Watches",
    "wholesale": "Wholesale",
    "retail": "Retail",
    "b2b_terms": "Trade terms",
}
# Their colour on screen (D94): what a customer sells has a gemstone; how they sell (wholesale,
# retail, trade terms) has none, so the product chips stand out.
TRADE_TONES: dict[str, str] = {
    "lab_grown": "emerald",
    "natural_diamonds": "sapphire",
    "loose_diamonds": "aqua",
    "bridal": "ruby",
    "fine_jewelry": "amethyst",
    "watches": "topaz",
}

_TOPICS: dict[str, re.Pattern[str]] = {
    "bridal": re.compile(
        # "engagement" only with a jewellery noun: "speaking engagements" is not bridal (out-5).
        r"\b(bridal|engagement (?:ring|band|set|jewel(?:le)?ry)s?\b|wedding (?:band|ring|set)s?"
        r"|solitaires?|halo ring)",
        re.I,
    ),
    "loose_diamonds": re.compile(
        r"\bloose (?:lab[- ]grown |natural )?(?:diamond|stone|gem)s?\b|"
        r"\bcertified (?:diamond|stone)s?",
        re.I,
    ),
    "lab_grown": re.compile(
        r"\blab[- ]?(?:grown|created|made)\b|\bman[- ]made diamonds?|\bcvd\b|\bhpht\b|"
        r"\bcultured diamonds?",
        re.I,
    ),
    "natural_diamonds": re.compile(
        r"\bnatural diamonds?\b|\b(?:earth[- ])?mined diamonds?\b|\bearth[- ]mined\b", re.I
    ),
    "fine_jewelry": re.compile(
        r"\bfine jewel(?:le)?ry\b|\b(?:10|14|18|22)\s?k(?:t|arat)?\b|\bplatinum\b|"
        r"\bgold (?:ring|necklace|earring|bracelet|pendant|chain)s?",
        re.I,
    ),
    "watches": re.compile(
        r"\b(?:watches|timepieces?|rolex|omega|patek|breitling|tag heuer|audemars)\b|"
        r"\bwatch (?:brand|repair|collection|service)s?",
        re.I,
    ),
    "wholesale": re.compile(
        r"\bwholesal(?:e|er|ers|ing)\b|\bto the trade\b|\btrade (?:only|accounts?|customers)\b|"
        r"\bdistribut(?:or|ors|ion)\b|\bmanufactur(?:er|ers|ing)\b",
        re.I,
    ),
    "retail": re.compile(
        r"\bretail(?:er|ers)?\b|\bshowrooms?\b|\bboutiques?\b|\bstores?\b|\bshop online\b|"
        r"\bvisit (?:us|our)\b|\bwalk[- ]in",
        re.I,
    ),
    "b2b_terms": re.compile(
        r"\bmemo\b|\bconsignment\b|\bnet ?(?:15|30|45|60|90)\b|\bminimum order|\bmoq\b|"
        r"\bdrop[- ]?ship|\bcredit terms?\b|\btrade (?:account|pricing|terms)",
        re.I,
    ),
    "store_count": re.compile(
        r"\b(?:\d+|two|three|four|five|six|seven|eight|nine|ten|several|multiple)\s+"
        r"(?:stores|locations|showrooms|boutiques|branches|outlets)\b",
        re.I,
    ),
}

# Claim fields that belong to a topic whatever their wording. "activity" (store hours, staff
# size, an album) is not a buying signal (out-4); a stale signal is passed in under another
# field name by build_profile, so only current ones count.
_BY_FIELD = {"brand": "brands", "b2b_terms": "b2b_terms", "signal": "signals",
             "price": "price"}  # fmt: skip
# A business winding down is not a reason to call sooner.
_CLOSING = re.compile(
    r"\b(?:going out of business|closing (?:down|sale|our doors)|store closing|closing-down|"
    r"liquidat(?:ion|ing)|retirement sale|lost (?:our|the) lease|everything must go)\b",
    re.I,
)

_PRICE = re.compile(r"(?:\$|usd\s?|us\$)\s?(\d[\d,]*(?:\.\d+)?)\s?(k\b)?", re.I)
_LUXURY = re.compile(r"\b(?:luxury|high[- ]end|haute|bespoke|couture)\b", re.I)
_BUDGET = re.compile(r"\b(?:affordable|budget|discount|lowest prices?|cheap|bargain)\b", re.I)


class JewelryProfile(BaseModel):
    bridal: list[Evidenced] = []
    loose_diamonds: list[Evidenced] = []
    lab_grown: list[Evidenced] = []
    natural_diamonds: list[Evidenced] = []
    fine_jewelry: list[Evidenced] = []
    watches: list[Evidenced] = []
    wholesale: list[Evidenced] = []
    retail: list[Evidenced] = []
    brands: list[Evidenced] = []
    store_count: list[Evidenced] = []
    b2b_terms: list[Evidenced] = []
    signals: list[Evidenced] = []
    price: list[Evidenced] = []
    diamond_type: Literal["lab_grown", "natural", "both"] | None = None
    business_model: Literal["wholesale", "retail", "both"] | None = None
    price_tier: PriceTier | None = None

    def is_empty(self) -> bool:
        return not any(
            getattr(self, name) for name in type(self).model_fields if name != "price_tier"
        )


def jewelry_profile(items: Iterable[tuple[str, Evidenced]]) -> JewelryProfile:
    """`items` are (claim field, evidenced claim) pairs from one research run."""
    found: dict[str, list[Evidenced]] = {}

    def add(topic: str, item: Evidenced) -> None:
        bucket = found.setdefault(topic, [])
        if len(bucket) < MAX_ITEMS and item not in bucket:
            bucket.append(item)

    for field, item in items:
        text = f"{item.value} {item.snippet or ''}"
        if field in _BY_FIELD and not (_BY_FIELD[field] == "signals" and _CLOSING.search(text)):
            add(_BY_FIELD[field], item)
        for topic, pattern in _TOPICS.items():
            if any(not _set_aside(text, m.start()) for m in pattern.finditer(text)):
                add(topic, item)
        if _PRICE.search(text) or _LUXURY.search(text) or _BUDGET.search(text):
            add("price", item)

    profile = JewelryProfile.model_validate(found)
    profile.diamond_type = _either(profile.lab_grown, profile.natural_diamonds,
                                   "lab_grown", "natural")  # fmt: skip
    profile.business_model = _either(profile.wholesale, profile.retail, "wholesale", "retail")
    profile.price_tier = price_tier(profile.price)
    return profile


_NEGATION = re.compile(
    r"\b(?:not|no|never|don't|do not|doesn't|does not|without|nor|neither|non)\b"
    r"(?:\W+\w+){0,2}\W*$",
    re.I,
)


# What a business measures itself against, not what it sells: "25% cheaper than natural
# diamonds", "an ethical alternative to mined diamonds", "lab-grown vs natural". A comparative
# is needed before "than", so "more than 500 natural diamonds" still counts.
_COMPARISON = re.compile(
    r"(?:\b(?:\w+er|more\s+\w+|less\s+\w+)\s+than|\b(?:vs\.?|versus|compared\s+(?:to|with)|"
    r"comparing|comparison\s+(?:of|with|to|between)|alternatives?\s+to|instead\s+of|unlike|"
    r"as\s+opposed\s+to|rival(?:s|ing|ling)?)\b)"
    r"(?:\W+\w+){0,2}\W*$",
    re.I,
)


def _negated(text: str, at: int) -> bool:
    """A keyword within two words after "not", "no", "never"... ("we do not sell lab-grown")
    is not a sign the business deals in it (D73)."""
    return _NEGATION.search(text[max(0, at - 60) : at]) is not None


def _set_aside(text: str, at: int) -> bool:
    """The keyword at `at` says nothing about what the business deals in: it is negated, or it
    is what the business compares itself with."""
    before = text[max(0, at - 60) : at]
    return _negated(text, at) or _COMPARISON.search(before) is not None


def _either[T: str](
    left: list[Evidenced], right: list[Evidenced], a: T, b: T
) -> T | Literal["both"] | None:
    if left and right:
        return "both"
    return a if left else b if right else None


def price_tier(items: list[Evidenced]) -> PriceTier | None:
    """Median stated price (<$1,000 budget, <$5,000 mid, else luxury); else the wording."""
    prices: list[float] = []
    for item in items:
        for amount, thousands in _PRICE.findall(f"{item.value} {item.snippet or ''}"):
            value = float(amount.replace(",", "")) * (1000 if thousands else 1)
            if value >= 20:  # "$5 off" is not a product price
                prices.append(value)
    if prices:
        median = statistics.median(prices)
        return "budget" if median < 1000 else "mid" if median < 5000 else "luxury"
    text = " ".join(f"{i.value} {i.snippet or ''}" for i in items)
    if _LUXURY.search(text):
        return "luxury"
    if _BUDGET.search(text):
        return "budget"
    return None


def trade_topics(profile: JewelryProfile | None) -> list[str]:
    """The TRADE_TOPICS keys this profile has evidence for, in TRADE_TOPICS order."""
    if profile is None:
        return []
    return [key for key in TRADE_TOPICS if getattr(profile, key)]
