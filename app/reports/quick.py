"""Luke's points, short and in a salesperson's words (D116, rewritten in D123, every one of his
questions covered since D125), with what is new and attractive about the company on top. Four
since D139, when Business Potential was taken out.
Point 1 is the five-line cold-call read of their website (D137).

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
from app.research.listings import without_phones
from app.research.social_signals import Picture, SocialSignals
from app.social.urls import platform_name

if TYPE_CHECKING:
    from app.reports.summary import SumPoint

HEADINGS = (
    "Website Research Criteria",
    "Social Media Research Criteria",
    "Pre-Call Preparation and Sales Approach",
    "Additional Research Parameters",
)
PRICE = {"budget": "Budget", "mid": "Mid-range", "luxury": "Luxury"}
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
    tag: str = ""  # "Confirmed" (a fact from their site) or "Opportunity" (our reading of it)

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
class Shot:
    """One of their posts with what it means for the call (D138)."""

    picture: Picture
    why: str  # how it helps the rep: an Opportunity, never a fact about them


@dataclass
class Block:
    n: int
    title: str
    tip: str
    tone: str
    points: list[Point]
    posts: list[Shot] = field(default_factory=list[Shot])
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


def _point(
    label: str, lines: list[Line], chips: list[str] | None = None, tag: str = ""
) -> list[Point]:
    return [Point(label, lines, chips or [], tag)] if lines or chips else []


CONFIRMED, OPPORTUNITY = "Confirmed", "Opportunity"
TWO = 170  # two short sentences: point 1 is read in 15 to 20 seconds before a cold call


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "?", "!")) else f"{text}."


def _what_they_do(v: ReportView, trade: dict[str, Any], where: str) -> list[Line]:
    """What they specialise in and their main lines, in two sentences at most."""
    kinds = cast(list[str], trade.get("kinds") or [])
    sells = [x.lower() for x in cast(list[str], trade.get("labels") or [])
             if x not in HOW_THEY_TRADE][:4]  # fmt: skip
    who = _join([k.lower() for k in kinds[:3]]).capitalize() if kinds else ""
    parts = [f"{who}{' in ' + where if where else ''}." if who else "",
             f"They sell {_join(sells)}." if sells else ""]  # fmt: skip
    text = " ".join(x for x in parts if x)
    if text:
        return [Line(text)]
    found = [c for c in v.claims_by_field.get("Products", []) if _from_text(c)]
    if found:
        return [Line(short(found[0].text, TWO), [found[0].number])]
    return _cited(v.summary, TWO)


# Where a call plan line stops saying what is true and starts saying what to make of it.
_COMMENT = re.compile(r", (?:so|which|a|an|making|meaning|giving you) ")


def _fact_only(text: str) -> str:
    """The fact without the comment on it ("..., so stock may be on your mind"): point 1 marks
    it Confirmed, and only the fact is."""
    head = _COMMENT.split(text, maxsplit=1)[0]
    return f"{head.rstrip(' ,;')}." if head != text and len(head) >= 25 else text


def _website(
    v: ReportView, trade: dict[str, Any], where: str, said: _Said, seen: list[Highlight]
) -> list[Point]:
    """Point 1 as five lines for a cold call (D137): what they do, one thing from their site to
    mention, the opportunity it suggests, what to offer first and why, and how to open. What
    their site shows is marked Confirmed; what we read into it is marked Opportunity. A line
    with nothing behind it is left out, never guessed."""
    out = _point("What they do", _what_they_do(v, trade, where), tag=CONFIRMED)
    for line in out[0].lines if out else []:
        said.new(line.text)

    # One detail to mention: what their own site says that makes them stand out.
    site = [h for h in seen if h.kind == "special" and h.source == "their website"]
    own = [p for p in v.personal_points if p.own and not p.text.rstrip().endswith("?")]
    picked: Highlight | None = None
    mention: Line | None = None
    for h in site:
        if said.new(h.text):
            picked, mention = h, Line(short(h.text, TWO), url=h.url)
            break
    if mention is None:
        for p in own:
            if said.new(p.text):
                mention = Line(short(_fact_only(p.text), TWO), p.refs)
                break
    if mention is None and site:
        picked, mention = site[0], Line(short(site[0].text, TWO), url=site[0].url)
        said.new(site[0].text)
    out += _point("Mention this", [mention] if mention else [], tag=CONFIRMED)

    # The opportunity: what their offer suggests they need, each resting on their own words.
    openings = cast(list[dict[str, Any]], trade.get("openings") or [])
    chance = [o for o in openings if not o.get("inferred")] or openings
    if chance:
        o = chance[0]
        need = short(str(o["need"]), TWO - len(str(o["title"])))
        out += _point("Business opportunity", [Line(f"{_sentence(str(o['title']))} {need}",
                                           url=o.get("url"))], tag=OPPORTUNITY)  # fmt: skip
    elif v.likely_needs:
        n = v.likely_needs[0]["need"]
        out += _point("Business opportunity", [Line(short(n.text, TWO), n.refs)], tag=OPPORTUNITY)

    # What to offer first, and why it fits them.
    a = v.assessment or {}
    offers = [o for o in cast(list[dict[str, Any]], a.get("offers") or []) if o.get("name")]
    if offers:
        o = offers[0]
        why = cast(CitedView | None, o.get("reason"))
        text = f"{o['name']}: {short(why.text, TWO)}" if why else f"{o['name']}."
        said.new(text)  # said once, here
        out += _point("Offer first", [Line(text, why.refs if why else [])], tag=OPPORTUNITY)
    elif v.opportunities:
        best = v.opportunities[0]
        out += _point("Offer first", [Line(f"{best.product_name}: {short(best.rationale, TWO)}",
                                           best.refs)], tag=OPPORTUNITY)  # fmt: skip

    # How to open: the question their own site prompts.
    asks = [q for q in v.discovery_questions if q.own]
    opener: Line | None = None
    if picked is not None and picked.say:
        opener = Line(greet(picked.say, None), ask=True)
    elif asks:
        opener = Line(greet(asks[0].text, None), asks[0].refs, ask=True)
    if opener is not None:
        said.new(opener.text)  # point 3's questions do not repeat it
    out += _point("Open with", [opener] if opener else [])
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


# Why a piece in their posts matters to us (D138): what it takes, in our words.
NEEDS: dict[str, str] = {
    "engagement": "Engagement rings need centre stones",
    "bands": "Bands are set with rows of small matched stones",
    "studs": "Studs sell in matched pairs",
    "tennis_necklace": "A tennis necklace takes many matched small stones",
    "tennis_bracelet": "A tennis bracelet takes many matched small stones",
    "pendants": "A pendant needs one good centre stone",
    "earrings": "Earrings need matched pairs",
    "bracelets": "Bracelets are set with small stones",
    "rings": "Rings need centre and side stones",
    "loose": "They sell loose stones",
}


def _why(p: Picture, products: list[str]) -> str:
    """How this post helps the call: what the piece in it takes, and which of ours fits."""
    shape = next((SHAPE_WORDS[x] for x in p.shapes if x in SHAPE_WORDS), None)
    # A watch's bracelet is its strap, not a piece set with stones.
    key = next((k for k in p.items if k in NEEDS
                and not (k == "bracelets" and "watches" in p.items)), None)  # fmt: skip
    ours = (_ours(products, (shape,)) if shape else None) or (
        _ours(products, TALK[key][3]) if key else None)  # fmt: skip
    if key:
        need = NEEDS[key]
        return f"{need}: offer {ours}." if ours else f"{need}: ask who supplies them."
    if shape:
        return (f"Shows {shape} stones: offer {ours}." if ours
                else f"Shows {shape} stones: ask how easy they are to find.")  # fmt: skip
    if "watches" in p.items:
        return "A watch post: ask which diamond pieces sell beside their watches."
    return "Mention it to show you follow their page, then ask what sells best now."


def _social(
    v: ReportView,
    s: SocialSignals | None,
    seen: list[Highlight],
    now: dt.datetime,
    said: _Said,
    products: list[str],
) -> list[Point]:
    """Point 2 as five lines for a cold call (D138): where and how often they post, what they
    promote now, what gets the best response, the opportunity it suggests, and one thing to
    mention with a question. What their posts show is Confirmed; what we read into it is
    Opportunity. No engagement figure is made up: likes are the platforms' own counts."""
    out: list[Point] = []
    pieces = s.pieces if s else None
    read = pieces.posts_read if pieces else 0
    items = [i for i in (pieces.items if pieces else []) if i.posts >= 2 or read <= 6][:4]

    # 1. Where they post and how often; a page found but not read is named as such.
    active = _active(v, now)
    others = [a for a in v.accounts if a.platform not in v.stats]
    if others:
        names = _join([platform_name(a.platform) for a in others[:3]])
        active.append(Line(f"Also on {names}; posts not read.", url=others[0].url))
    out += _point("Activity", active[:3], tag=CONFIRMED)

    # 2. What they promote now: the pieces they post most, then their newest launch.
    promo: list[Line] = []
    if items:
        parts = [f"{i.label.lower()} ({i.posts} of {read})" for i in items[:2]]
        promo.append(Line(f"They post most about {_join(parts)}.", url=items[0].urls[0]
                          if items[0].urls else None))  # fmt: skip
    # What their posts push comes first, then what is new on their pages.
    new = sorted((h for h in seen if h.kind in ("posts", "new") and h.source != "their website"),
                 key=lambda h: h.kind != "posts")  # fmt: skip
    fresh = [h for h in new if said.new(h.text)]
    if fresh:
        promo.append(Line(short(fresh[0].text, TWO), url=fresh[0].url))
    elif s and s.launches:
        p = s.launches[0]
        promo.append(Line(f"{p.day.day} {p.day:%b}: {short(p.excerpt, 110)}", url=p.url))
    out += _point("Promoting now", promo, tag=CONFIRMED)

    # 3. What their followers answer to: their own items compared, and the top post's count.
    best = pieces.best if pieces else None
    engage: list[Line] = []
    if best is not None:
        one = TALK[best.key][1] if best.key in TALK else best.label.lower()
        engage.append(Line(f"Their {one} posts get the most likes and comments.",
                           url=best.urls[0]))  # fmt: skip
    top = s.top_posts[0] if s and s.top_posts else None
    if top is not None and top.engagement > 0:
        engage.append(Line(f"Top post, {top.day.day} {top.day:%b}: {top.engagement:,} likes and "
                           "comments.", url=top.url))  # fmt: skip
    out += _point("Best response", engage, tag=CONFIRMED)

    # 4. The opportunity: which of ours their posts call for, and why.
    calls: list[str] = []
    for i in items[:2]:
        ours = _ours(products, TALK[i.key][3]) if i.key in TALK else None
        if ours and i.key in NEEDS and not any(f"offer {ours}." in x for x in calls):
            calls.append(f"{NEEDS[i.key]}: offer {ours}.")
    for shape, n in (pieces.shapes if pieces else [])[:2]:
        ours = _ours(products, (SHAPE_WORDS[shape],)) if shape in SHAPE_WORDS else None
        if ours and n >= 2 and not any(f"offer {ours}." in x for x in calls):
            calls.append(f"{n} posts show {SHAPE_WORDS[shape]} stones: offer {ours}.")
    out += _point("Business opportunity", [Line(x) for x in calls[:2]], tag=OPPORTUNITY)

    # 5. One thing to mention, with the question it opens.
    talk: Line | None = None
    lead = next((i for i in items if TALK.get(i.key, ("", "", ""))[2]), None)
    if lead is not None and read and lead.posts >= 3 and lead.posts / read >= OFTEN:
        many, _, question, _ = TALK[lead.key]
        # "Most" only for what they really post most: watches can lead and are not ours.
        first = lead is items[0]
        opener = (f"Most of your posts are {many}." if first and lead.posts / read >= MOST
                  else f"You post a lot of {many}.")  # fmt: skip
        talk = Line(f"{opener} {question}", ask=True)
    elif best is not None:
        many = TALK[best.key][0] if best.key in TALK else best.label.lower()
        talk = Line(f"I noticed your {many} get a great response online. Is that what sells "
                    "best in the store too?", ask=True)  # fmt: skip
    else:
        posted = next((h for h in new if h.say), None)
        if posted is not None:
            talk = Line(greet(posted.say, None), ask=True)
    if talk is not None:
        said.new(talk.text)
    out += _point("Talking point", [talk] if talk else [])
    return out


def _shots(s: SocialSignals | None, products: list[str]) -> list[Shot]:
    return [Shot(p, _why(p, products)) for p in (s.pictures if s else [])]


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
    fresh = [p for p in own if said.new(p.text)]
    out += _point("Mention", [Line(short(greet(p.text, contact)), p.refs) for p in fresh[:3]])
    needs = [n["need"] for n in v.likely_needs[:3]]
    likely = [short(re.sub(r"^They (?:probably|may) need ", "", n.text)) for n in needs]
    out += _point("They may need", [Line(t[:1].upper() + t[1:], n.refs)
                                    for t, n in zip(likely, needs, strict=True)])  # fmt: skip
    ask = [n["question"] for n in v.likely_needs[:2]] + v.discovery_questions
    ask = [q for q in ask if said.new(q.text)]  # not the one point 1 opens with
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
    # From point 1 before D137: the website facts a rep may still want during the call.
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
    channels = said.lines(v, "Sales channels", 1, _from_text) + said.lines(v, "Trade terms", 1)
    out += _point("How they sell", channels)
    out += _point("Brands", said.lines(v, "Brands", 2))
    g = cast(dict[str, Any] | None, trade.get("google"))
    if g and g.get("rating") is not None:
        count = g.get("rating_count")
        text = f"{g['rating']:g} stars{f' from {count:,} reviews' if count else ''}."
        out += _point("Google rating", [Line(text, url=g.get("url"))])
    for listing in cast(list[dict[str, Any]], trade.get("listings") or []):
        out += _point(str(listing.get("directory") or "Listing"), [_listed(listing)])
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


def _listed(listing: dict[str, Any]) -> Line:
    """A Yelp or Manta listing in one line (D143): its rating, and the name it is listed under,
    which can differ from the name on file. Phone numbers stay out of the line."""
    title = str(listing.get("title") or "")
    name = re.split(r"\s+[-|]\s+", title, maxsplit=1)[0].strip()
    rating, count = listing.get("rating"), listing.get("rating_count")
    if isinstance(rating, int | float):
        stars = f"{rating:g} stars{f' from {count:,} reviews' if isinstance(count, int) else ''}"
        text = f"{stars}, listed as {name}." if name else f"{stars}."
    else:
        about = without_phones(str(listing.get("snippet") or "")).strip(" ,.")
        text = f"Listed as {name}{f': {about}' if about else ''}." if name else f"{about}."
    return Line(short(text), url=listing.get("url"))


# What a salesperson should know and the research did not find: the question that finds out, by
# block and by the points that would have answered it.
TO_ASK: dict[int, tuple[tuple[tuple[str, ...], str], ...]] = {
    1: (
        (("What they do",), "What sells best for you right now?"),
        (("Business opportunity", "Offer first"), "What is hardest for you to source right now?"),
    ),
    2: (
        (("Activity",), "Which social page do you use most with your customers?"),
        (("Promoting now",), "Which pieces sell best for you right now?"),
    ),
    4: (
        (("Price level",), "What price range do your customers usually buy in?"),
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
    for listing in cast(list[dict[str, Any]], trade.get("listings") or []):
        stars, count = listing.get("rating"), listing.get("rating_count")
        liked = isinstance(stars, int | float) and stars >= 4.5
        if liked and isinstance(count, int) and count >= 20:
            where = str(listing.get("directory") or "Yelp")
            special.append(Spark(f"{where} customers give them {stars:g} of 5 stars "
                                 f"({count:,} reviews).", url=listing.get("url"),
                                 source=where))  # fmt: skip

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
    """The four blocks for this report. `contact` fills names in spoken lines only when someone
    has asked to see the contact details on this page."""
    from app.web.deps import place  # the app's one way to write a place; imported late (cycle)

    now = now or dt.datetime.now(dt.UTC)
    c = v.customer
    s = cast(SocialSignals | None, trade.get("social"))
    seen = cast(list[Highlight], trade.get("highlights") or [])
    posts = _shots(s, cast(list[str], trade.get("products") or []))
    said = _Said()
    products = cast(list[str], trade.get("products") or [])
    new, special = _sparks(v, trade, seen, now, said)
    found = (
        ("website", "sapphire", _website(v, trade, place(c), said, seen)),
        ("social", "amethyst", _social(v, s, seen, now, said, products)),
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
