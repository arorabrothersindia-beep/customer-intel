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
    "simulants": "Moissanite",
    "custom": "Custom work",
    "wholesale": "Wholesale",
    "retail": "Retail",
    "b2b_terms": "Trade terms",
}
# What kind of business they are (D108), most specific first. Shown as words, not chips.
BUSINESS_KINDS: dict[str, str] = {
    "manufacturer": "Manufacturer",
    "wholesale": "Wholesaler",
    "designer": "Designer brand",
    "retail": "Retail jeweller",
    "online": "Online store",
    "custom": "Custom maker",
    "pawn_estate": "Estate and pre-owned",
}
# A broader kind whose every quote is also a narrower kind's says nothing new: "we manufacture"
# is wholesale by its wording, and "our online store" is retail by its.
_COVERED_BY = {"wholesale": "manufacturer", "retail": "online"}
# Their colour on screen (D94): what a customer sells has a gemstone; how they sell (wholesale,
# retail, trade terms) has none, so the product chips stand out.
TRADE_TONES: dict[str, str] = {
    "lab_grown": "emerald",
    "natural_diamonds": "sapphire",
    "loose_diamonds": "aqua",
    "bridal": "ruby",
    "fine_jewelry": "peridot",
    "watches": "topaz",
}

# "Free repairs for manufacturing defects", "the manufacturer's warranty": a repair or
# warranty policy, not a business that makes jewellery.
_NOT_WARRANTY = r"(?![\u2019']s)(?!\s+(?:defects?|faults?|warrant(?:y|ies)|guarantees?))"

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
        r"\bdistribut(?:or|ors|ion)\b|\bmanufactur(?:er|ers|ing)\b" + _NOT_WARRANTY,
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
    # D108: what their current offer says about what they may need.
    "simulants": re.compile(
        r"\bmoissanite\b|\bcubic zirconia\b|\bcz (?:ring|stone|earring)s?\b|"
        r"\b(?:diamond )?simulants?\b",
        re.I,
    ),
    "custom": re.compile(
        r"\bcustom(?:[- ](?:made|designed|design|designs|jewel(?:le)?ry|rings?|orders?|pieces?"
        r"|work))?\b|\bbespoke\b|\bmade[- ]to[- ]order\b|\bdesign your own\b|\bcad\b",
        re.I,
    ),
    "melee": re.compile(
        r"\btennis (?:bracelet|necklace)s?\b|\beternity (?:band|ring)s?\b|\bpav[eé]\b|"
        r"\bmelee\b|\bhalo\b|\bcalibrated (?:diamond|stone)s?\b|\bcluster (?:ring|earring)s?\b",
        re.I,
    ),
    "fancy": re.compile(
        r"\bfancy[- ](?:shape|colou?r|cut)(?:ed|s)?\b|"
        r"\b(?:oval|pear|marquise|radiant|cushion|asscher|princess|heart|emerald)[- ]"
        r"(?:cut|shaped?)\b|\b(?:pink|yellow|blue|green|champagne|canary) diamonds?\b|"
        r"\bcolou?red diamonds?\b",
        re.I,
    ),
    # Coloured diamonds alone (D109): an interest of its own, narrower than fancy shapes.
    "coloured": re.compile(
        r"\bcolou?red diamonds?\b|\bfancy[- ]colou?r(?:ed|s)?\b|"
        r"\b(?:pink|yellow|blue|green|champagne|canary|cognac) diamonds?\b",
        re.I,
    ),
    "gemstones": re.compile(
        r"\b(?:sapphires?|rubies|ruby|emeralds?(?![- ]cut)|tanzanites?|opals?|gemstones?"
        r"|colou?red (?:stones|gems))\b",
        re.I,
    ),
    "supply": re.compile(
        r"\bsold[- ]out\b|\bback[- ]?order(?:ed|s)?\b|\bwait(?:ing)?[- ]?list\b|"
        r"\blead[- ]times?\b|\bpre[- ]?orders?\b|"
        r"\b\d+\s*(?:-|to)\s*\d+\s*(?:weeks|business days)\b",
        re.I,
    ),
    "manufacturer": re.compile(
        r"\bmanufactur(?:e|er|ers|es|ing)\b"
        + _NOT_WARRANTY
        + r"|\bin[- ]house (?:workshop|production|manufacturing)\b"
        r"|\bour (?:own )?(?:workshop|factory|atelier)\b",
        re.I,
    ),
    # Their own designs, not "designer brands" they stock or a piece "designed by" a brand.
    "designer": re.compile(
        r"\bjewel(?:le)?ry designers?\b|\bdesigner[- ]jewel(?:l)?ers?\b|"
        r"\b(?:our|in[- ]house) designers?\b|\bdesigned in[- ]house\b|\bour (?:own )?designs\b|"
        r"\b(?:our|own) jewel(?:le)?ry (?:brand|label)\b",
        re.I,
    ),
    "online": re.compile(
        r"\bonline[- ]only\b|"
        r"\bonline (?:\w+ ){0,2}(?:store|shop|boutique|retailer|jewel(?:l)?ers?)\b|"
        r"\be-?commerce\b|\bshop online\b|\bships? (?:nationwide|worldwide)\b|\bfree shipping\b",
        re.I,
    ),
    "pawn_estate": re.compile(
        r"\bpawn(?:[- ]?shops?|brokers?)?\b|\bestate jewel(?:le)?ry\b|"
        r"\bwe buy (?:gold|diamonds|jewel(?:le)?ry)\b|\bcash for gold\b|\bpre[- ]owned\b|"
        r"\bvintage\b|\bantique\b",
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
             "price": "price", "business_model": "business"}  # fmt: skip
# A business winding down is not a reason to call sooner.
_CLOSING = re.compile(
    r"\b(?:going out of business|closing (?:down|sale|our doors)|store closing|closing-down|"
    r"liquidat(?:ion|ing)|retirement sale|lost (?:our|the) lease|everything must go)\b",
    re.I,
)

# A signal that is growth: somewhere new, something new, someone new. A sale or an event is a
# signal of activity, not of a business adding suppliers.
_GROWTH = re.compile(
    r"\bnew (?:store|showroom|location|boutique|branch|shop|collection|line|website)s?\b|"
    r"\b(?:grand )?opening\b|\bopened\b|\blaunch(?:ed|es|ing)?\b|\bexpan(?:d|ds|ded|ding|sion)\b|"
    r"\bhiring\b|\bjoin our team\b|\bcoming soon\b|\bin the works\b",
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
    simulants: list[Evidenced] = []
    custom: list[Evidenced] = []
    melee: list[Evidenced] = []
    fancy: list[Evidenced] = []
    coloured: list[Evidenced] = []
    gemstones: list[Evidenced] = []
    supply: list[Evidenced] = []
    manufacturer: list[Evidenced] = []
    designer: list[Evidenced] = []
    online: list[Evidenced] = []
    pawn_estate: list[Evidenced] = []
    business: list[Evidenced] = []  # the facts that say what kind of business they are
    diamond_type: Literal["lab_grown", "natural", "both"] | None = None
    business_model: Literal["wholesale", "retail", "both"] | None = None
    price_tier: PriceTier | None = None
    kinds: list[str] = []  # BUSINESS_KINDS keys

    def is_empty(self) -> bool:
        return not any(
            getattr(self, name) for name in type(self).model_fields if name != "price_tier"
        )


class Opening(BaseModel):
    """Something in their current offer that points to a sale (D108): a hint for choosing what
    to offer and ask about, resting on the facts in `evidence`. Never read out as a fact."""

    key: str
    title: str  # what we found, e.g. "Makes custom pieces"
    need: str  # what it suggests they need, in words a rep can act on
    evidence: list[Evidenced]


MAX_OPENINGS = 6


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
    profile.kinds = [key for key in BUSINESS_KINDS if _shows_kind(profile, key)]
    return profile


def _shows_kind(profile: JewelryProfile, key: str) -> bool:
    items: list[Evidenced] = getattr(profile, key)
    narrower: list[Evidenced] = getattr(profile, _COVERED_BY[key]) if key in _COVERED_BY else []
    return any(item not in narrower for item in items)


def openings(profile: JewelryProfile | None) -> list[Opening]:
    """What their current offer suggests they may need, most telling first, at most
    MAX_OPENINGS. Each rests on the quotes that raised it; none is a guess about what they
    do not sell, only about what was found on their channels."""
    if profile is None:
        return []
    p = profile
    rules: list[tuple[str, list[Evidenced], str, str]] = [
        ("natural_only", p.natural_diamonds if not p.lab_grown else [],
         "Natural diamonds, no lab-grown found",
         "Lab-grown would be a new, lower-priced line next to the natural stones they sell."),
        ("simulants", p.simulants, "Sells moissanite or simulants",
         "Lab-grown diamonds are the step up for their buyers who want a real diamond."),
        ("lab_grown", p.lab_grown, "Already sells lab-grown",
         "Ask who supplies them now and what they would change: a second source is an easy "
         "start."),
        ("custom", p.custom, "Makes custom or made-to-order pieces",
         "Custom work needs loose stones to order, matched to each design."),
        ("bridal", p.bridal, "Sells bridal and engagement jewellery",
         "Engagement rings need centre stones: ask about solitaires and matched pairs."),
        ("melee", p.melee, "Tennis, eternity, pavé or halo pieces",
         "These take many small calibrated stones (melee): ask what sizes they use."),
        ("fancy", p.fancy, "Fancy shapes or coloured diamonds",
         "Ask which shapes and colours they buy most and how hard they are to find."),
        ("supply", p.supply, "Sold out, waiting lists or long lead times",
         "Ask about stock and lead times: supply may be holding their sales back."),
        ("volume", [*p.manufacturer, *(i for i in p.wholesale if i not in p.manufacturer)],
         "Makes or wholesales jewellery",
         "A volume buyer: ask what sizes and quantities they buy each month."),
        # "Sold out" is a supply hint and a sale is no growth.
        ("growth", [i for i in p.signals if i not in p.supply
                    and _GROWTH.search(f"{i.value} {i.snippet or ''}")],
         "Growing: a new store, collection or hire",
         "Growth is when a business adds suppliers: ask what the new line or store needs."),
    ]  # fmt: skip
    found = [
        Opening(key=key, title=title, need=need, evidence=items[:2])
        for key, items, title, need in rules
        if items
    ]
    return found[:MAX_OPENINGS]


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


# Hashtags run words together ("#labgrowndiamonds"), so the word rules above miss them; these
# parts name a topic wherever they appear in a tag (D109).
_HASHTAG_PARTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("lab_grown", ("labgrown", "labdiamond", "labcreated", "labmade", "growndiamond",
                   "cvddiamond", "hpht")),
    ("natural_diamonds", ("naturaldiamond", "mineddiamond", "earthmined")),
    ("coloured", ("fancycolor", "fancycolour", "coloreddiamond", "coloureddiamond",
                  "pinkdiamond", "yellowdiamond", "bluediamond", "champagnediamond")),
    ("fancy", ("fancyshape", "fancycolor", "fancycolour", "ovaldiamond", "peardiamond",
               "emeraldcut", "marquise", "radiantcut", "cushioncut", "coloreddiamond",
               "coloureddiamond", "pinkdiamond", "yellowdiamond")),
    ("custom", ("custom", "bespoke", "madetoorder", "designyourown")),
    ("bridal", ("engagementring", "bridal", "weddingband", "weddingring", "proposal",
                "shesaidyes", "solitaire")),
    ("melee", ("tennisbracelet", "tennisnecklace", "eternityband", "eternityring", "pave",
               "halo")),
    ("simulants", ("moissanite", "cubiczirconia")),
    ("gemstones", ("sapphire", "ruby", "gemstone", "tanzanite")),
    ("loose_diamonds", ("loosediamond",)),
    ("watches", ("watch", "rolex", "timepiece")),
)  # fmt: skip


def post_topics(text: str, hashtags: Iterable[str] = ()) -> set[str]:
    """The topics one post shows, from its words (by the same rules as facts, negations and
    comparisons set aside) and its hashtags."""
    found = {
        topic
        for topic, pattern in _TOPICS.items()
        if any(not _set_aside(text, m.start()) for m in pattern.finditer(text))
    }
    for raw in hashtags:
        tag = raw.lstrip("#").casefold()
        for topic, parts in _HASHTAG_PARTS:
            if any(part in tag for part in parts) and not tag.startswith("customer"):
                found.add(topic)
    return found
