"""The whole company in 5 to 10 points for an outbound call (D129), at the bottom of the dashboard
result and of the company page.

The first two or three are there to attract: their own news or what they are proud of, with a line
to say, and why they should talk to us. The rest make the talk easy: who they are, what they need,
what to offer, what to ask, what to answer and how to finish. Put together from the points above it
with no model call, so it can never say something the page does not.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from app.fmt import greet
from app.reports.quick import Block, Line, Point, Spark, short
from app.reports.view import ReportView

MIN_POINTS, MAX_POINTS, HOOKS = 5, 10, 3
WHY_US = 190  # the offer line is spoken: a whole sentence, rather than cut
# Where they are is known to both sides: no reason to listen.
_WHERE = re.compile(r"\b(?:based|located) (?:in|at)\b|\bprimary market\b|"
                    r"\byour business is in\b", re.I)  # fmt: skip
_FULL_STOP = re.compile(r"(?<![.!?])$")


@dataclass
class SumPoint:
    label: str
    text: str
    say: str = ""  # words to say to them
    spoken: bool = False  # the text itself is said to them
    hook: bool = False  # one of the attractive points on top
    refs: list[int] = field(default_factory=list[int])
    url: str | None = None


# What people like to talk about goes first: an event over a post about studs, a workshop of
# their own over a plain line. A careers page is no news to open with.
_EVENT = re.compile(
    r"\b(?:launch\w*|part(?:y|ies)|event|show|booth|award\w*|won|anniversary|opened|opening|"
    r"collection|edit|sale|collaborat\w*)\b", re.I,
)  # fmt: skip
_PROUD = re.compile(
    r"\b(?:since|years?|decades?|generations?|family|award\w*|workshop|in-house|by hand|handmade|"
    r"every|only|first|free|certified|gemologist\w*)\b|\d%", re.I,
)  # fmt: skip
_DULL = re.compile(r"\b(?:careers?|hiring) (?:or \w+ )?page\b", re.I)
_STRONG = re.compile(r"\d|IGI|certif|New York", re.I)


def _hooks(
    v: ReportView, new: list[Spark], special: list[Spark], strengths: list[str], contact: Any
) -> list[SumPoint]:
    """What makes them want to listen. A remark with words to say beats one without."""
    out: list[SumPoint] = []

    def best(sparks: list[Spark], liked: re.Pattern[str]) -> list[Spark]:
        kept = [x for x in sparks if not _DULL.search(x.text)]
        return sorted(kept, key=lambda x: (not x.say, not liked.search(x.text)))  # stable

    def spark(label: str, x: Spark) -> SumPoint:
        return SumPoint(label, x.text, x.say, refs=x.refs, url=x.url, hook=True)

    news = best(new, _EVENT)
    proud = best([x for x in special if x.say or x.refs], _PROUD)
    out += [spark("Their news", x) for x in news[:1]]
    out += [spark("Admire this", x) for x in proud[:1]]
    mine = [
        p for p in v.personal_points
        if p.own and not _WHERE.search(p.text) and not p.text.rstrip().endswith("?")
    ]  # fmt: skip
    for p in mine:
        if len(out) >= HOOKS - 1:
            break
        text = greet(short(p.text), contact)
        if all(_differs(text, x.text) for x in out):
            out.append(SumPoint("Tell them", text, refs=p.refs, spoken=True, hook=True))
    if len(out) < HOOKS - 1:
        more = [*[("Their news", x) for x in news[1:]], *[("Admire this", x) for x in proud[1:]]]
        out += [spark(label, x) for label, x in more][: HOOKS - 1 - len(out)]
    if v.value_proposition:
        out.append(SumPoint("Why us", greet(short(v.value_proposition.text, WHY_US), contact),
                            refs=v.value_proposition.refs, spoken=True, hook=True))  # fmt: skip
    for p in v.advantages:
        if len(out) >= 2:
            break
        out.append(SumPoint("Our strength", short(p.text), refs=p.refs, hook=True))
    # Nothing to say about them yet: what we say about ourselves (Settings, Products).
    for text in sorted(strengths, key=lambda t: not _STRONG.search(t)):
        if len(out) >= 2:
            break
        if all(_differs(text, x.text) for x in out):
            out.append(SumPoint("Our strength", _stop(short(text)), hook=True))
    return out[:HOOKS]


def _differs(a: str, b: str) -> bool:
    """Not the same thing again in other words."""
    mine, theirs = ({w[:5] for w in re.findall(r"[a-z0-9]{4,}", t.casefold())} for t in (a, b))
    return not mine or not theirs or len(mine & theirs) < 0.6 * min(len(mine), len(theirs))


def _stop(text: str) -> str:
    return _FULL_STOP.sub(".", text.strip(), count=1)


def summary(
    v: ReportView,
    blocks: list[Block],
    new: list[Spark],
    special: list[Spark],
    strengths: list[str],
    contact: Any = None,
) -> list[SumPoint]:
    points: dict[tuple[int, str], Point] = {
        (b.n, p.label): p for b in blocks for p in b.points
    }  # fmt: skip

    def lines(n: int, label: str) -> list[Line]:
        p = points.get((n, label))
        return p.lines if p else []

    def chips(n: int, label: str) -> list[str]:
        p = points.get((n, label))
        return p.chips if p else []

    def first(n: int, label: str, title: str, **kw: Any) -> Iterator[SumPoint]:
        for x in lines(n, label)[:1]:
            yield SumPoint(title, x.text, refs=x.refs, url=x.url, **kw)

    out = _hooks(v, new, special, strengths, contact)

    sells = ", ".join(c.lower() for c in chips(1, "They sell")[:4])
    who = next((x.text.rstrip(".") for x in lines(1, "Who they are")), "")
    if who or sells:
        text = f"{who}. They sell {sells}." if who and sells else _stop(who or f"They sell {sells}")
        out.append(SumPoint("Who they are", text))
    # What they post most, said only when it is a real share of their posts.
    posted = [
        (re.sub(r": \d+ of \d+ posts\.$", "", x.text).lower(), x)
        for x in lines(2, "Posts most about")[:2]
        if int(re.search(r": (\d+) of", x.text).group(1)) >= 3  # pyright: ignore[reportOptionalMemberAccess]
    ]
    if posted:
        text = f"They post most about {' and '.join(name for name, _ in posted)}."
        if best := lines(2, "Best response"):
            text += " " + best[0].text
        talk = lines(2, "Say on the call")
        out.append(SumPoint("Their posts", text, say=talk[0].text if talk else "",
                            url=posted[0][1].url))  # fmt: skip
    out += first(4, "They may need", "They may need")
    if offers := chips(3, "Offer them")[:3]:
        out.append(SumPoint("Offer them", _stop(", ".join(offers))))
    asked = {x.say for x in out} | {x.text for x in out}
    ask = next((x for x in lines(4, "Ask") if all(_differs(x.text, a) for a in asked if a)), None)
    if ask:
        out.append(SumPoint("Ask", ask.text, refs=ask.refs, spoken=True))
    for x in lines(4, "If they say")[:1]:
        out.append(SumPoint("If they say", f"“{x.text}”", say=x.reply or ""))
    out += first(4, "Finish with", "Finish with", spoken=True)

    # Little is known: what a rep can still go by, until there are five.
    spare = [
        *first(4, "Start with", "Start with", spoken=True),
        *first(4, "Your mindset", "Your mindset"),
        *first(3, "Worth a call?", "Worth a call?"),
        *first(4, "With us", "With us"),
        *(SumPoint("Ask", q, spoken=True) for b in blocks for q in b.missing),
    ]
    for p in spare:
        if len(out) >= MIN_POINTS:
            break
        out.append(p)
    return out[:MAX_POINTS]


def as_text(name: str, points: list[SumPoint]) -> str:
    """The summary to paste in a message or a note, without the numbers of the sources."""
    out = [name, ""]
    for n, p in enumerate(points, 1):
        text = f"“{p.text}”" if p.spoken else p.text
        out.append(f"{n}. {p.label}: {text}")
        if p.say:
            out.append(f"   Say: “{p.say}”")
    return "\n".join(out)
