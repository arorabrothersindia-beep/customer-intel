"""Luke's five points, short and in a salesperson's words (D116, rewritten in D123, every one of
his questions covered since D125), with what is new and attractive about the company on top.

Put together from the research already done, with no model call: every line is a checked fact,
a figure worked out from them, or a line of the sales brief. A point with nothing behind it is
never filled in: where a salesperson should know it, the block ends with the question to ask. No
line is cut in the middle of a sentence, and nothing is said twice.
"""

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from app.fmt import greet, local
from app.models import Customer
from app.reports.view import CitedView, ClaimView, ReportView
from app.research.highlights import NEW_DAYS, Highlight
from app.research.social_signals import Interest, PostRef, SocialSignals
from app.social.urls import platform_name

if TYPE_CHECKING:
    from app.reports.summary import SumPoint

HEADINGS = (
    "Website Research Criteria",
    "Social Media Research Criteria",
    "Business Potential and Opportunity Identification",
    "Pre-Call Preparation and Sales Approach",
    "Additional Research Parameters",
)
PRICE = {"budget": "Budget", "mid": "Mid-range", "luxury": "Luxury"}
LEVEL = {"high": "High", "medium": "Medium", "low": "Low"}
WORTH = {"high": "Yes, call them soon", "medium": "Yes, worth a call", "low": "Low priority"}
HOW_THEY_TRADE = ("Wholesale", "Retail", "Trade terms")  # how they sell, not what
LONG = 110  # a line a person takes in at a glance


@dataclass
class Line:
    text: str
    refs: list[int] = field(default_factory=list[int])
    url: str | None = None
    ask: bool = False  # words to say aloud, shown as speech
    reply: str | None = None  # what to answer, for an objection


@dataclass
class Point:
    label: str
    lines: list[Line] = field(default_factory=list[Line])
    chips: list[str] = field(default_factory=list[str])

    @property
    def short_links(self) -> bool:
        """A few names that link out ("Facebook, X"), shown on one line."""
        return bool(self.lines) and all(x.url and len(x.text) <= 24 for x in self.lines)


@dataclass
class Spark:
    """Something new or attractive about them, and what a salesperson can say about it."""

    text: str
    say: str = ""
    url: str | None = None
    source: str = ""
    at: dt.datetime | None = None
    refs: list[int] = field(default_factory=list[int])


@dataclass
class Block:
    n: int
    title: str
    tip: str
    tone: str
    points: list[Point]
    posts: list[PostRef] = field(default_factory=list[PostRef])
    missing: list[str] = field(default_factory=list[str])  # not found: the question to ask


@dataclass
class Quick:
    headline: str  # the company in one sentence
    blocks: list[Block]
    new: list[Spark] = field(default_factory=list[Spark])
    special: list[Spark] = field(default_factory=list[Spark])
    summary: "list[SumPoint]" = field(default_factory=list["SumPoint"])  # 5 to 10 points (D129)


def short(text: str, limit: int = LONG) -> str:
    """The text, or its first whole sentence or clause: never cut in the middle of a word or
    thought. A single long sentence stays whole."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    first = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"])", text)[0]
    if len(first) <= limit:
        return first
    for mark in ("; ", ", since ", ", because ", ", so ", ", which ", ", while ", ", and "):
        head = first.split(mark)[0]
        if 25 <= len(head) <= limit and head != first:
            return head.rstrip(" ,;:") + "."
    return first


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _cited(view: CitedView | None, limit: int = LONG) -> list[Line]:
    return [Line(short(view.text, limit), view.refs)] if view else []


_ADDRESS = re.compile(r"\d+ \w+ (?:avenue|ave|street|st|road|rd|blvd|suite)\b", re.I)


def _from_text(c: ClaimView) -> bool:
    return c.basis == "text"


def _fresh(c: ClaimView) -> bool:
    return not c.stale


def _not_the_rating(c: ClaimView) -> bool:
    return not _OWN_WORDS.search(c.text)


class _Said:
    """What the page has said already: the same thing in another block is noise."""

    def __init__(self) -> None:
        self.words: list[set[str]] = []

    def new(self, text: str) -> bool:
        words = {w[:5] for w in re.findall(r"[a-z0-9]{4,}", text.casefold())}
        if words and any(len(words & seen) >= 0.7 * len(words) for seen in self.words):
            return False
        self.words.append(words)
        return True

    def lines(
        self, v: ReportView, name: str, n: int, keep: "Callable[[ClaimView], bool] | None" = None
    ) -> list[Line]:
        """Up to n facts of this kind that were not said yet, the proven ones first."""
        claims: list[ClaimView] = v.claims_by_field.get(name, [])
        found = sorted(
            claims, key=lambda c: (c.status != "verified", "diamond" not in c.text.lower())
        )
        out: list[Line] = []
        for c in found:
            if len(out) == n:
                break
            if (keep is None or keep(c)) and self.new(c.text):
                out.append(Line(short(c.text), [c.number]))
        return out

    def cited(self, views: list[CitedView], n: int) -> list[Line]:
        out: list[Line] = []
        for p in views:
            if len(out) < n and self.new(p.text):
                out += _cited(p)
        return out


def _point(label: str, lines: list[Line], chips: list[str] | None = None) -> list[Point]:
    return [Point(label, lines, chips or [])] if lines or chips else []


def _website(v: ReportView, trade: dict[str, Any], where: str, said: _Said) -> list[Point]:
    kinds = cast(list[str], trade.get("kinds") or [])
    labels = cast(list[str], trade.get("labels") or [])
    sells = [x for x in labels if x not in HOW_THEY_TRADE]
    out: list[Point] = []
    if kinds:
        words = [k.lower() for k in kinds[:3]]
        who = _join(words).capitalize()
        out += _point("Who they are", [Line(f"{who}{' in ' + where if where else ''}.")])
    out += _point("They sell", [], sells[:6])
    out += _point("Pieces to know", said.lines(v, "Products", 3, _from_text))
    out += _point("Brands", said.lines(v, "Brands", 2))
    price = next((c for c in v.claims_by_field.get("Prices", [])
                  if c.text.startswith("Prices on their website run from ")), None)  # fmt: skip
    tier = PRICE.get(str(trade.get("price_tier")))
    if price:
        span = price.text.removeprefix("Prices on their website run from ")
        span = re.sub(r"\s*\(\d+ prices? seen\)", "", span).rstrip(".")
        text = f"{tier}: {span}." if tier else f"{span[:1].upper()}{span[1:]}."
        out += _point("Price level", [Line(text, [price.number])])
    elif tier:
        out += _point("Price level", [Line(f"{tier}.")])
    out += _point("Their customers", said.lines(v, "Target markets", 2))
    out += _point("Their place", said.lines(v, "Positioning", 2))
    channels = said.lines(v, "Sales channels", 1, _from_text) + said.lines(v, "Trade terms", 1)
    out += _point("How they sell", channels)
    openings = cast(list[dict[str, Any]], trade.get("openings") or [])
    chance = [
        Line(f"{o['title']}. {str(o['need']).split(':')[0].rstrip('.')}.") for o in openings[:2]
    ]
    out += _point("Our chance", chance + [Line(f"{o['title']}.") for o in openings[2:3]])
    if trade.get("site") and out:
        site = re.sub(r"^https?://(www\.)?|/$", "", str(trade["site"]))
        out.append(Point("Website", [Line(site, url=str(trade["site"]))]))
    return out


def _rhythm(per_month: float, last: dt.datetime | str | None, now: dt.datetime) -> str:
    when = dt.datetime.fromisoformat(last) if isinstance(last, str) else last
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    day = local(when) if when else None
    last_words = f"last post {day.day} {day:%b %Y}" if day else ""
    if when is None or (now - when).days > 180:
        return f"quiet, {last_words}" if last_words else "quiet"
    pace = round(per_month)
    often = f"about {pace} posts a month" if pace > 1 else "posts now and then"
    return f"{'active, ' if (now - when).days <= 45 else ''}{often}, {last_words}"


def _stat(stats: Any, name: str) -> Any:
    if isinstance(stats, dict):
        return cast(dict[str, Any], stats).get(name)
    return getattr(stats, name, None)


# What a caller says about the item they post most, and which of our products it calls for: the
# first product whose name has one of the words (D130). Watches are not ours to talk about.
# key: (the item in a sentence, one of them, the question, words naming the product it calls for).
TALK: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "engagement": ("engagement rings", "engagement ring",
                   "Which centre stone shapes are couples asking for this season?",
                   ("solitaire", "round", "oval")),
    "bands": ("wedding and eternity bands", "band",
              "Where do you get the small matched stones for them?", ("melee", "layout")),
    "studs": ("stud earrings", "stud", "Which sizes and shapes sell best for you?", ("pair",)),
    "tennis_necklace": ("tennis necklaces", "tennis necklace",
                        "How do you source the matched stones for them?", ("melee", "layout")),
    "tennis_bracelet": ("tennis bracelets", "tennis bracelet",
                        "How do you source the matched stones for them?", ("melee", "layout")),
    "pendants": ("pendants and necklaces", "pendant",
                 "Which stone shapes do your customers pick for them?",
                 ("solitaire", "pear", "oval")),
    "earrings": ("earrings", "earring", "Do you need matched pairs for them?", ("pair",)),
    "bracelets": ("bracelets and bangles", "bracelet",
                  "Which diamond sizes do you set in them?", ("melee",)),
    "rings": ("rings", "ring", "Which stones do your customers ask for most?",
              ("solitaire", "round")),
    "loose": ("loose diamonds", "loose diamond", "Which sizes and shapes do you need most?",
              ("solitaire", "round")),
    "watches": ("watches", "watch", "", ()),
}  # fmt: skip
MOST, OFTEN = 0.4, 0.15  # of the posts read: "most of your posts", "you post a lot of"
SHAPE_WORDS = {"Oval": "oval", "Pear": "pear", "Emerald cut": "emerald", "Cushion": "cushion",
               "Marquise": "marquise", "Asscher": "asscher", "Princess": "princess",
               "Radiant": "radiant", "Heart": "heart", "Coloured diamonds": "colour"}  # fmt: skip


def _ours(products: list[str], words: tuple[str, ...]) -> str | None:
    for word in words:
        for name in products:
            if word in name.casefold():
                return name
    return None


def _active(v: ReportView, now: dt.datetime) -> list[Line]:
    """How often they post, per page, without follower counts: those say nothing to a caller."""
    out: list[Line] = []
    for a in v.accounts:
        stats = v.stats.get(a.platform)
        if stats is None:
            continue
        text = _rhythm(float(_stat(stats, "posts_per_month") or 0), _stat(stats, "last_post"), now)
        out.append(Line(f"{platform_name(a.platform)}: {text}.", url=a.url))
    return out


def _social(
    v: ReportView,
    s: SocialSignals | None,
    seen: list[Highlight],
    now: dt.datetime,
    said: _Said,
    products: list[str],
) -> list[Point]:
    """What their own posts say about what they sell (D130): the pieces they post most, the
    shapes and stones in them, what gets the best response, what is new, and what to say."""
    out: list[Point] = []
    pieces = s.pieces if s else None
    read = pieces.posts_read if pieces else 0
    items = [i for i in (pieces.items if pieces else []) if i.posts >= 2 or read <= 6][:4]
    out += _point("Posts most about", [
        Line(f"{i.label}: {i.posts} of {read} posts.", url=i.urls[0] if i.urls else None)
        for i in items
    ])  # fmt: skip
    shapes = [f"{label} ({n})" for label, n in (pieces.shapes if pieces else [])[:5] if n >= 1]
    out += _point("Shapes and stones", [], shapes)
    best = pieces.best if pieces else None
    if best is not None:
        one = TALK[best.key][1] if best.key in TALK else best.label.lower()
        out += _point("Best response", [Line(f"Their {one} posts get the most likes and "
                                             "comments.", url=best.urls[0])])  # fmt: skip
    new = [Line(h.text, url=h.url) for h in seen if h.kind == "new" and said.new(h.text)]
    if not new and s and s.launches:
        p = s.launches[0]
        new = [Line(f"{p.day.day} {p.day:%b}: {short(p.excerpt, 90)}", url=p.url)]
    out += _point("New pieces", new[:2])
    how = [Line(h.text, url=h.url) for h in seen if h.kind == "posts" and said.new(h.text)]
    out += _point("What they push", how[:3])
    liked: list[Interest] = list(s.interest) if s else []
    wants = [Line(f"{i.label}: {i.level}.") for i in liked if i.level != "none"]
    none = [i.label.lower() for i in liked if i.level == "none"]
    if wants and none:
        wants.append(Line(f"Not clear on {_join(none)}, so ask."))
    out += _point("Interest in", wants)
    talk: list[Line] = []
    top = next((i for i in items if TALK.get(i.key, ("", "", ""))[2]), None)
    if top is not None and read and top.posts >= 3 and top.posts / read >= OFTEN:
        many, _, question, _ = TALK[top.key]
        # "Most" only for what they really post most: watches can lead and are not ours.
        first = top is items[0]
        lead = (f"Most of your posts are {many}." if first and top.posts / read >= MOST
                else f"You post a lot of {many}.")  # fmt: skip
        talk.append(Line(f"{lead} {question}", ask=True))
    if best is not None and best is not top:
        many = TALK[best.key][0] if best.key in TALK else best.label.lower()
        talk.append(Line(f"I noticed your {many} get a great response online. Is that what "
                         "sells best in the store too?", ask=True))  # fmt: skip
    out += _point("Say on the call", talk)
    shown = (pieces.shapes if pieces else [])[:2]
    wanted = [_ours(products, TALK[i.key][3]) for i in items[:2] if i.key in TALK]
    wanted += [_ours(products, (SHAPE_WORDS[shape],)) for shape, _ in shown if shape in SHAPE_WORDS]
    offer = [x for x in dict.fromkeys(wanted) if x]
    out += _point("Their posts call for", [], offer[:3])
    out += _point("Posting", _active(v, now))
    others = [a for a in v.accounts if a.platform not in v.stats]
    if others:
        out += _point("Also on", [Line(platform_name(a.platform), url=a.url) for a in others[:4]])
    return out


def _potential(v: ReportView, trade: dict[str, Any], c: Customer, said: _Said) -> list[Point]:
    a = v.assessment or {}
    out: list[Point] = []
    score = c.priority_score
    findings = cast(list[dict[str, Any]], a.get("findings") or [])
    found = {str(f["key"]): cast(list[CitedView], f["points"]) for f in findings if f.get("points")}
    if a.get("potential"):
        why = cast(CitedView | None, a.get("priority_reason") or a.get("potential_reason"))
        words = WORTH.get(str(a.get("priority") if a.get("priority") != "unknown"
                              else a["potential"]), "")  # fmt: skip
        fit = f"{a['potential']} potential" if a["potential"] in LEVEL else ""
        head = ", ".join(x for x in (fit, f"fit {score} of 100" if score is not None else "") if x)
        out += _point("Worth a call?", [Line(f"{words} ({head})." if words and head
                                             else f"{words or head}."),
                                        *(said.cited([why], 1) if why else [])])  # fmt: skip
    elif score is not None:
        band = "high" if score >= 60 else "medium" if score >= 40 else "low"
        out += _point("Worth a call?", [Line(f"{WORTH[band]} (fit {score} of 100).")])
    buying: list[Line] = []
    if a.get("capacity") in LEVEL:
        buying.append(Line(f"{LEVEL[a['capacity']]}."))
    buying += said.cited(found.get("purchasing", []), 2)
    e = trade.get("estimate")
    if e is not None and e.available and e.yearly:
        low, high = e.yearly
        buying.append(Line(f"Could be worth {e.currency} {low:,.0f} to {high:,.0f} a year."))
    out += _point("Buying power", buying)
    out += _point("Needs now", said.cited(found.get("demand", []), 2))
    offers = cast(list[dict[str, Any]], a.get("offers") or [])
    names = [str(o["name"]) for o in offers] or [o.product_name for o in v.opportunities]
    out += _point("Offer them", [], list(dict.fromkeys(names))[:4])
    why_these = [
        Line(f"{o['name']}: {short(re.sub('^They ', 'they ', o['reason'].text))}",
             o["reason"].refs)
        for o in offers if o.get("reason")
    ]  # fmt: skip
    out += _point("Why these", why_these[:2])
    out += _point("Room for us", said.cited(found.get("gaps", []), 2))
    out += _point("Add-on sale", said.cited(found.get("cross_sell", []), 1))
    again = [Line(f"{LEVEL[a['repeat_level']]} chance.")] if a.get("repeat_level") in LEVEL else []
    out += _point("Repeat orders", again + said.cited(found.get("repeat", []), 1))
    level = a.get("partnership_level")
    lasting = [Line(f"{LEVEL[level]} chance.")] if level in LEVEL else []
    out += _point("Long term", lasting + said.cited(found.get("partnership", []), 1))
    out += _point("Growing?", said.cited(found.get("growth", []), 1))
    return out


def _with_us(c: Customer) -> str:
    if c.last_sale_on:
        return f"Last ordered from us on {c.last_sale_on.day} {c.last_sale_on:%b %Y}."
    return "No order from us yet." if c.segment else "New to us: no order on record."


def _mindset(v: ReportView, trade: dict[str, Any], c: Customer) -> str:
    """How to come across, from what we know: Jeremy's "what should be the mindset"."""
    labels = cast(list[str], trade.get("labels") or [])
    kinds = cast(list[str], trade.get("kinds") or [])
    if c.last_sale_on:
        return "They know us. Ask how it went and what changed before you offer anything."
    if "Lab-grown" in labels:
        return ("They already have a lab-grown supplier. Come as a second source, not as a "
                "replacement.")  # fmt: skip
    if any(k in ("Manufacturer", "Wholesaler", "Wholesale") for k in kinds):
        return "They are the trade. Talk stones, sizes and supply, not retail."
    if "Custom work" in labels:
        return "They make to order. Ask about their next piece first, then talk stones."
    return "You are a guest. Be curious about their work first, sell second."


def _precall(
    v: ReportView, trade: dict[str, Any], c: Customer, contact: Any, said: _Said
) -> list[Point]:
    out = _point("With us", [Line(_with_us(c))])
    if v.objective:
        out += _point("Aim of the call", [Line(greet(short(v.objective.text), contact),
                                               v.objective.refs)])  # fmt: skip
    out += _point("Your mindset", [Line(_mindset(v, trade, c))])
    if v.opener:
        out += _point("Start with", [Line(greet(v.opener.text, contact), v.opener.refs, ask=True)])
    own = [p for p in v.personal_points if p.own and not p.text.rstrip().endswith("?")]
    out += _point("Mention", [Line(short(greet(p.text, contact)), p.refs) for p in own[:3]])
    needs = [n["need"] for n in v.likely_needs[:3]]
    likely = [short(re.sub(r"^They (?:probably|may) need ", "", n.text)) for n in needs]
    out += _point("They may need", [Line(t[:1].upper() + t[1:], n.refs)
                                    for t, n in zip(likely, needs, strict=True)])  # fmt: skip
    ask = [n["question"] for n in v.likely_needs[:2]] + v.discovery_questions
    out += _point("Ask", [Line(q.text, q.refs, ask=True) for q in ask[:4]])
    if v.value_proposition:
        out += _point("Our offer", [Line(greet(v.value_proposition.text, contact),
                                         v.value_proposition.refs, ask=True)])  # fmt: skip
    answers = [o for o in v.objections if o.get("objection") and o.get("response")][:2]
    out += _point("If they say", [Line(str(o["objection"]), ask=True,
                                       reply=str(o["response"])) for o in answers])  # fmt: skip
    if v.close:
        out += _point("Finish with", [Line(greet(v.close.text, contact), v.close.refs, ask=True)])
    return out


_OWN_WORDS = re.compile(r"Google (?:shows|rating|reviews?)|The Google business profile", re.I)


def _additional(v: ReportView, trade: dict[str, Any], said: _Said) -> list[Point]:
    out: list[Point] = []
    g = cast(dict[str, Any] | None, trade.get("google"))
    if g and g.get("rating") is not None:
        count = g.get("rating_count")
        text = f"{g['rating']:g} stars{f' from {count:,} reviews' if count else ''}."
        out += _point("Google rating", [Line(text, url=g.get("url"))])
    praise = said.lines(v, "What customers say", 3, _not_the_rating)
    out += _point("Customers say", praise)
    stores = str(trade.get("stores") or "")
    place = said.lines(v, "Locations", 1)
    out += _point("Stores", [Line(short(stores))] if stores else place)
    out += _point("Services", said.lines(v, "Services", 2))
    out += _point("Certificates", said.lines(v, "Certifications", 2))
    out += _point("Lately", said.lines(v, "Recent activity", 2, _fresh))
    out += _point("Buying signs", said.lines(v, "Buying signals", 2, _fresh))
    out += _point("Who supplies them", said.lines(v, "Diamond sourcing", 2))
    a = v.assessment or {}
    for f in cast(list[dict[str, Any]], a.get("findings") or []):
        if f.get("key") == "suppliers" and f.get("points"):
            out += _point("Competitors", said.cited(cast(list[CitedView], f["points"]), 2))
    return out


# What a salesperson should know and the research did not find: the question that finds out, by
# block and by the points that would have answered it.
TO_ASK: dict[int, tuple[tuple[tuple[str, ...], str], ...]] = {
    1: (
        (("They sell", "Pieces to know"), "What sells best for you right now?"),
        (("Their customers",), "Who are your main customers?"),
        (("Price level",), "What price range do your customers usually buy in?"),
    ),
    2: (
        (("Posting", "Also on"), "Which social page do you use most with your customers?"),
        (("Posts most about",), "Which pieces sell best for you right now?"),
    ),
    3: (
        (("Buying power",), "How often do you buy loose stones, and roughly how many?"),
        (("Needs now",), "What are you planning for the next season?"),
        (("Growing?",), "Are you adding new lines, stores or staff this year?"),
    ),
    5: (
        (("Who supplies them", "Competitors"), "Who supplies your diamonds today?"),
        (("Certificates",), "Which certificates do your customers ask for, IGI or GIA?"),
        (("Buying signs", "Lately"), "When do you place your next stone order?"),
    ),
}  # fmt: skip
NEW_FIELDS = ("Recent activity", "Buying signals")
SPECIAL_FIELDS = ("What customers say", "Certifications", "Positioning", "Brands")


def _sparks(
    v: ReportView, trade: dict[str, Any], seen: list[Highlight], now: dt.datetime, said: _Said
) -> tuple[list[Spark], list[Spark]]:
    """What is new and what is attractive: read from their posts, reviews and pages (D125), else
    the dated and the proudest facts, so a company researched before that shows something too."""

    def recent(at: dt.datetime | None) -> bool:
        return at is not None and (now - at).days <= NEW_DAYS

    def spark(h: Highlight) -> Spark:
        return Spark(h.text, h.say, h.url, h.source, h.at)

    new = [spark(h) for h in seen if h.kind == "new" and recent(h.at) and said.new(h.text)]
    new.sort(key=lambda x: x.at or now, reverse=True)
    special = [spark(h) for h in seen if h.kind == "special" and said.new(h.text)][:4]
    g = cast(dict[str, Any] | None, trade.get("google"))
    if g and (g.get("rating") or 0) >= 4.5 and (g.get("rating_count") or 0) >= 20:
        special.append(Spark(f"Google customers give them {g['rating']:g} of 5 stars "
                             f"({g['rating_count']:,} reviews).", url=g.get("url"),
                             source="Google"))  # fmt: skip

    def facts(fields: tuple[str, ...], dated: bool) -> list[Spark]:
        out: list[Spark] = []
        for name in fields:
            for c in v.claims_by_field.get(name, []):
                if c.status != "verified" or c.basis not in ("text", "site"):
                    continue
                if dated and (c.stale or not recent(c.observed_at)):
                    continue
                if _OWN_WORDS.search(c.text) or _ADDRESS.search(c.text) or not said.new(c.text):
                    continue
                out.append(Spark(short(c.text), refs=[c.number], at=c.observed_at if dated
                                 else None))  # fmt: skip
        return out

    if len(new) < 2:
        new += facts(NEW_FIELDS, True)[: 3 - len(new)]
    if not any(h.kind == "special" for h in seen):
        special = [*facts(SPECIAL_FIELDS, False)[:3], *special]
    return new[:4], special[:5]


def quick(
    v: ReportView, trade: dict[str, Any], *, contact: Any = None, now: dt.datetime | None = None
) -> Quick:
    """The five blocks for this report. `contact` fills names in spoken lines only when someone
    has asked to see the contact details on this page."""
    from app.web.deps import place  # the app's one way to write a place; imported late (cycle)

    now = now or dt.datetime.now(dt.UTC)
    c = v.customer
    s = cast(SocialSignals | None, trade.get("social"))
    seen = cast(list[Highlight], trade.get("highlights") or [])
    posts = [p for p in (s.top_posts if s else []) if p.embed][:2]
    said = _Said()
    products = cast(list[str], trade.get("products") or [])
    new, special = _sparks(v, trade, seen, now, said)
    found = (
        ("website", "sapphire", _website(v, trade, place(c), said)),
        ("social", "amethyst", _social(v, s, seen, now, said, products)),
        ("potential", "emerald", _potential(v, trade, c, said)),
        ("precall", "ruby", _precall(v, trade, c, contact, said)),
        ("additional", "topaz", _additional(v, trade, said)),
    )
    blocks = [
        Block(n, HEADINGS[n - 1], tip, tone, points, posts if n == 2 else [], _to_ask(n, points))
        for n, (tip, tone, points) in enumerate(found, 1)
    ]
    from app.reports.summary import summary  # late: it is made of the points above

    return Quick(
        short(v.summary.text, 220) if v.summary else "", blocks, new, special,
        summary(v, blocks, new, special, cast(list[str], trade.get("strengths") or []), contact),
    )  # fmt: skip


def _to_ask(n: int, points: list[Point]) -> list[str]:
    have = {p.label for p in points}
    return [question for labels, question in TO_ASK.get(n, ()) if not have & set(labels)]
