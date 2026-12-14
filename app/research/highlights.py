"""What is new and what is attractive about a company, for a salesperson (D125).

The facts (analyze.py) say what a company is. A rep also wants what a person sees who scrolls
through their posts before a call: what they are doing now, what they are proud of, and one thing
to say about it. One call reads the stored posts, reviews and main pages for that. Code then keeps
only what it can stand behind: a quote found word for word in the post or page, no figure that is
not there, nothing personal, and a checker that agrees the quote says it. Nothing new is fetched.
"""

import datetime as dt
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal, cast

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm.router import (
    Budget,
    BudgetExhaustedError,
    CustomerCapError,
    LLMUnavailableError,
    Router,
)
from app.models import Customer, ResearchRun, SocialAccount, SocialPost, Source
from app.research import prompts
from app.research.listings import LISTING_ADAPTERS, YELP_ADAPTER
from app.research.pipeline import WEBSITE_ADAPTER, StepContext, same_site
from app.research.places import GOOGLE_ADAPTERS

log = logging.getLogger(__name__)

HIGHLIGHTS_VERSION = "highlights-2026-12-02.1"
NEW_DAYS = 120  # older than this is not news
MAX_EACH = 5
PAGES = 6
PAGE_CHARS = 5_000
MAX_CHARS = 70_000
# Company website text counts too, but what is new comes from dated posts only.
NO_FIGURE = "a figure that is not there"
Kind = Literal["new", "special", "posts"]

HIGHLIGHTS_SYSTEM = f"""You read one company's social posts, customer reviews and website for a
salesperson who is about to call them and wants to sound like someone who looked.

{prompts.UNTRUSTED}

{prompts.SENSITIVE} Never name a private person: no owner, staff, reviewer, model or customer
names. Never copy phone numbers, email addresses or prices of single pieces.

Give three lists:
- new: what is happening at this company now, from posts of the last few months (up to 5, the
  most useful first): a new collection or piece, a sale or offer, an event or trade show, a new
  store, an award, a milestone, a collaboration, a busy season. One item for one thing, even when
  many posts are about it. When it is over by today's date, say it in the past tense.
- special: what makes this company attractive or different, the things they are proud of or their
  customers praise (up to 5): years in business, a family trade, their own workshop, a famous
  location, a signature piece or technique, rare stones, an award or press mention, a promise to
  their customers, what reviews praise. Only what another jeweller could not say as well. Never
  plain facts such as "sells rings" or "has an online store".
- posts: what their posts show about how they sell (up to 4): which pieces and stones they push,
  the style and buyer they speak to, how they present a piece.

For every item:
- text: one short plain sentence about the company, at most 110 characters, in simple English a
  salesperson takes in at a glance. Say the concrete thing. No hype words, no advice. Never
  repeat the company's name: begin with what they do ("Held a ...", "Cuts every stone ...").
- doc: the id of the one document it comes from.
- quote: the words that show it, copied exactly, character for character, from that document (10
  to 200 characters). An item without an exact quote is thrown away. Everything in "text" must be
  in that document, and the heart of it in the quote: a checker reads both and throws away an
  item that says one thing more. One fact in one item, never two joined together. Nothing about
  likes, views or how people reacted: those are counted elsewhere. One review is "one customer
  says", not "customers say". Never add a word such as "signature", "new", "often" or "known
  for" that they do not use.
- say: one natural sentence the salesperson can say to them about it ("you" and "your"): a genuine
  remark or an open question that gets them talking. No selling, no promise, no flattery words
  such as "amazing", no likes or follower numbers, nothing the quote does not support. It is said
  to the owner of the business, never to one of their customers: ask how their programme works for
  their customers, not how it worked for "you".

Fewer good items are better than five weak ones; an empty list is fine."""


class SeenOut(BaseModel):
    text: str
    doc: str = Field(description="Document id, e.g. P3 or S1")
    quote: str = Field(description="Exact text copied from that document")
    say: str = Field(default="", description="One sentence to say to them about it")


class HighlightsOut(BaseModel):
    new: list[SeenOut] = Field(default_factory=list[SeenOut])
    special: list[SeenOut] = Field(default_factory=list[SeenOut])
    posts: list[SeenOut] = Field(default_factory=list[SeenOut])


@dataclass(frozen=True)
class Highlight:
    """One checked item, as the page shows it."""

    kind: Kind
    text: str
    say: str
    url: str | None
    source: str  # "Instagram", "their website", "a Google review"
    at: dt.datetime | None


_EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f\u200d]")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


# "Sam Sample is a gemologist", "its founder, Sam Sample", "the owner's son": people, not the
# company, unless the name is the company's own.
_NAMED = re.compile(
    r"^([A-Z][a-z]+ [A-Z][a-z]+) (?:is|was|has|founded|runs|owns|leads)\b|"
    r"\b(?:owner|founder|gemologist|jeweler|jeweller|designer|artist|manager|goldsmith)s?"
    r"[ ,:]{1,2}([A-Z][a-z]+ [A-Z][a-z]+)"
)
_FAMILY = re.compile(
    r"\b(?:son|daughter|wife|husband|father|mother|dad|mom|brother|sister|fianc[e\u00e9]+)s?\b",
    re.I,
)


_SPOKEN = re.compile(r"\b(?:you|your|yours)\b", re.I)  # a caption's words, not a note about them
# A line said to the company as if it were its own customer.
_AS_CUSTOMER = re.compile(
    r"\b(?:when|did|have|had) you (?:upgrade|bought|buy|order|got engaged|propose|chose)\w*|"
    r"\byour (?:own )?(?:wedding|proposal|engagement ring|fianc|stack|anniversary)",
    re.I,
)


def _bare(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.casefold())


def _about_a_person(text: str, company: str | None) -> bool:
    if _FAMILY.search(text):
        return True
    own = (company or "").casefold()
    return any(
        (m.group(1) or m.group(2)).casefold() not in own for m in _NAMED.finditer(text)
    )  # fmt: skip


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def _clean(text: str) -> str:
    """Plain text on one line, without emoji and the dashes a model likes."""
    text = _EMOJI.sub("", text)
    text = re.sub(r"\s*[\u2013\u2014]\s*", ", ", text)
    return " ".join(text.split()).strip()


def _order(docs: list[Any]) -> list[Any]:
    """The posts first: they are what this reads for. Then reviews and listings, then the main
    pages."""
    posts = [d for d in docs if d.kind == "post"]
    listed = ("Google", "Yelp", "Manta")  # reviews and directory listings (D114, D143)
    google = [d for d in docs if d.kind == "page" and d.label.startswith(listed)]
    pages = [d for d in docs if d.kind == "page" and not d.label.startswith(listed)]
    return [*posts, *google, *pages[:PAGES]]


def _render(docs: list[Any]) -> str:
    parts: list[str] = []
    used = 0
    for d in docs:
        body = str(d.text)[:PAGE_CHARS].replace("</document", "</ document")
        label = re.sub(r"\s+https?://\S+", "", str(d.label)) if d.kind == "post" else d.label
        block = f'<document id="{d.id}" type="{d.kind}" source="{label}">\n{body}\n</document>'
        if used + len(block) > MAX_CHARS:
            break
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts)


def _fits(kind: Kind, item: SeenOut, doc: Any, company: str | None, today: dt.date) -> str | None:
    """Why this item is not kept, or None."""
    from app.chat.thread import scrub_contacts  # late: a cycle otherwise
    from app.research.analyze import is_sensitive, quote_found

    if not quote_found(item.quote, doc.text):
        return "quote not found"
    if is_sensitive(f"{item.text} {item.quote}", company):
        return "sensitive"
    if _about_a_person(item.text, company):
        return "about a person"
    if _SPOKEN.search(item.text) or (doc.kind == "post" and _bare(item.text) in _bare(doc.text)):
        return "copied, not told"  # "Send this to him" is their caption, not a note about them
    if scrub_contacts(item.text) != item.text:
        return "contact details"
    if not _numbers(item.text) <= _numbers(f"{doc.text} {doc.label}"):
        return NO_FIGURE
    if kind == "new" and (
        doc.kind != "post" or not doc.posted_at or (today - doc.posted_at.date()).days > NEW_DAYS
    ):
        return "not a recent post"
    if kind == "posts" and doc.kind != "post":
        return "not a post"
    return None


def _around(doc: Any, quote: str) -> str:
    """What the checker reads: the whole post with its day, or the page around the quote."""
    from app.research.analyze import normalize

    body = " ".join(str(doc.text).split())
    if doc.kind == "post":
        return f"Posted {doc.posted_at:%A %d %B %Y}: {body[:1500]}"
    at = normalize(body).find(normalize(quote)[:60])
    return quote if at < 0 else body[max(0, at - 600) : at + len(quote) + 600]


_FLATTERY = re.compile(
    r"\b(?:amazing|stunning|incredible|gorgeous|fantastic|love(?:d|ly)?|wonderful|impress\w*|"
    r"beautiful\w*|follower\w*|likes)\b",
    re.I,
)


def _say(text: str, doc: Any, company: str | None, offer: str) -> str:
    """The line to say, or "" when it says more than it may."""
    from app.chat.thread import scrub_contacts
    from app.reports.generate import promises_unoffered
    from app.research.analyze import is_sensitive

    line = _clean(text)
    bad = (
        not 12 <= len(line) <= 220
        or is_sensitive(line, company)
        or scrub_contacts(line) != line
        or not _numbers(line) <= _numbers(doc.text)
        or promises_unoffered(line, offer)
        or _about_a_person(line, company)
        or _AS_CUSTOMER.search(line) is not None
        or _FLATTERY.search(line) is not None
    )
    return "" if bad else line


@dataclass(frozen=True)
class ToRead:
    """Everything the reading needs from the database, so it can run beside the other calls."""

    text: str
    docs: list[Any]
    company: str | None
    offer: str
    model: str
    today: dt.date


def prepare(ctx: StepContext, docs: list[Any]) -> ToRead:
    from app.reports.profile import latest_profile  # late: a cycle otherwise

    today = dt.datetime.now(dt.UTC).date()
    posts = sum(d.kind == "post" for d in docs)
    name = ctx.customer.company_name
    profile = latest_profile(ctx.db)
    text = (
        f"Today is {today:%A} {today.day} {today:%B %Y}. Company: {name}. "
        f"{posts} posts are given, newest first per platform.\n\n{_render(_order(docs))}"
    )
    return ToRead(
        text, docs, name,
        f"{profile.offering} {profile.proof_points}".casefold() if profile else "",
        ctx.settings.llm_route("highlights").model, today,
    )  # fmt: skip


def read_highlights(
    given: ToRead, llm: Router | None, budget: Budget, sink: Any
) -> dict[str, Any] | None:
    """The checked items, ready to store with the run; None when the AI could not answer, so a
    later run asks again. Never a reason for the research to fail. Always asked live: a batch
    round of minutes for a tenth of a rupee is not worth the wait (D110)."""
    if llm is None or not given.docs:
        return None
    name, main, offer = given.company, given.model, given.offer
    answered: list[str] = []

    def note(call: Any) -> None:
        if call.status == "ok":
            answered.append(call.model)
        sink(call)

    try:
        out = llm.run(
            "highlights", system=HIGHLIGHTS_SYSTEM, content=[{"type": "text", "text": given.text}],
            output=HighlightsOut, prompt_version=HIGHLIGHTS_VERSION, budget=budget, sink=note,
        )  # fmt: skip
        dropped: list[str] = []
        kept, weak = _checked_items(out, given, llm, budget, note, dropped)
        if weak:
            # Most of these say one thing too many. The writer gets the checker's words back and
            # one chance to say less; what still does not stand is thrown away.
            try:
                again = llm.run(
                    "highlights", system=REPAIR_SYSTEM,
                    content=[{"type": "text", "text": _repair_prompt(weak, given.today)}],
                    output=HighlightsOut, prompt_version=HIGHLIGHTS_VERSION, budget=budget,
                    sink=note,
                )  # fmt: skip
                said = [k.item.text for k in kept]
                more, _ = _checked_items(again, given, llm, budget, note, dropped, said)
                kept += more
            except (LLMUnavailableError, CustomerCapError, BudgetExhaustedError) as exc:
                log.info("items were not reworded: %s", exc)
    except (LLMUnavailableError, CustomerCapError, BudgetExhaustedError) as exc:
        log.info("what is new and attractive was not read: %s", exc)
        return None
    except Exception:  # an extra on top of the research: no fault here may fail the research
        log.exception("what is new and attractive could not be read")
        return None
    if any(m.startswith("ollama/") for m in answered) and not main.startswith("ollama/"):
        return None  # the small local model is not good enough to speak for a company
    order: dict[Kind, int] = {"new": 0, "special": 1, "posts": 2}
    items_out: list[dict[str, Any]] = [
        {
            "kind": k.kind, "text": k.item.text, "quote": k.item.quote[:300],
            "say": _say(k.item.say, k.doc, name, offer),
            "source": k.doc.kind, "id": str(k.doc.row_id),
        }
        for k in sorted(kept, key=lambda k: order[k.kind])
    ]  # fmt: skip
    return {"version": HIGHLIGHTS_VERSION, "items": items_out, "dropped": dropped}


@dataclass(frozen=True)
class _Item:
    kind: Kind
    item: SeenOut
    doc: Any
    note: str = ""


def _words(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z0-9]{4,}", text.casefold())}


def _checked_items(
    out: HighlightsOut, given: ToRead, llm: Router, budget: Budget, sink: Any,
    dropped: list[str], said: list[str] | None = None,
) -> tuple[list[_Item], list[_Item]]:  # fmt: skip
    """The items that stand, and those whose quote is real but says less than they do."""
    from app.research import analyze

    by_id = {d.id: d for d in given.docs}
    found: list[_Item] = []
    weak: list[_Item] = []
    seen = [_words(t) for t in said or []]
    groups: list[tuple[Kind, list[SeenOut]]] = [
        ("new", out.new), ("special", out.special), ("posts", out.posts),
    ]  # fmt: skip
    for kind, items in groups:
        for item in items[:MAX_EACH]:
            doc = by_id.get(item.doc.strip().upper())
            clean = item.model_copy(update={"text": _clean(item.text)[:200]})
            why = (
                "no such document" if doc is None
                else _fits(kind, clean, doc, given.company, given.today)
            )  # fmt: skip
            words = _words(clean.text)
            if why is None and any(len(words & s) > 0.6 * len(words) for s in seen):
                why = "said already"
            if why is not None:
                dropped.append(f"{kind}: {why}")
                if why == NO_FIGURE and doc is not None:
                    weak.append(_Item(kind, clean, doc, "a figure in it is not in the document"))
                continue
            seen.append(words)
            found.append(_Item(kind, clean, doc))
    checked = [
        analyze._Checked(  # pyright: ignore[reportPrivateUsage]
            prompts.ClaimOut(field="other", text=i.item.text, evidence=[
                prompts.EvidenceOut(doc=i.item.doc, quote=i.item.quote)]),
            [(i.doc, _around(i.doc, i.item.quote), True)],
        )
        for i in found
    ]  # fmt: skip
    if checked:
        analyze._verify(llm, checked, budget, sink)  # pyright: ignore[reportPrivateUsage]
    good: list[_Item] = []
    for i, check in zip(found, checked, strict=True):
        if check.status == "verified" or (check.status == "inferred" and _in_its_words(i)):
            good.append(i)
        else:
            dropped.append(f"{i.kind}: the quote does not say it")
            weak.append(_Item(i.kind, i.item, i.doc, check.note or ""))
    return good, weak


def _in_its_words(i: _Item) -> bool:
    """The checker calls a true line "partial" over a word. Such a line stands when nearly every
    word of it is in the document; anything the writer added on top does not."""
    from app.research.analyze import normalize

    words = _words(i.item.text) - {"offer", "sells", "shows", "poste", "posts", "custo", "makes"}
    there = _words(normalize(f"{i.doc.text} {i.doc.label}"))
    return bool(words) and len(words & there) >= 0.8 * len(words)


REPAIR_SYSTEM = f"""You correct short notes about one company for a salesperson. Each note said
more than its document does. Rewrite it so that every word of "text" stands in the document: drop
the part the checker objects to and keep one concrete fact. Keep the list it is in, its doc and an
exact quote from that document. "text": one short plain sentence of at most 110 characters that
begins with what they do, without the company's name. "say": one natural sentence or open question
to the owner of the business about it (not to a customer of theirs), no flattery and no promise.
Tell it in your own words, never as their caption says it to followers. Leave a note out when
nothing worth saying is left.

{prompts.UNTRUSTED}

{prompts.SENSITIVE} Never name a private person."""


def _repair_prompt(weak: list[_Item], today: dt.date) -> str:
    return f"Today is {today:%A} {today.day} {today:%B %Y}; what is over is in the past.\n\n" + (
        "\n\n"
    ).join(
        f"List: {w.kind}. Note: {w.item.text}\nChecker: {w.note}\n"
        f'<document id="{w.doc.id}">\n'
        + _around(w.doc, w.item.quote).replace("</document", "</ document")
        + "\n</document>"
        for w in weak
    )


def stored(db: Session, customer: Customer) -> list[Highlight]:
    """The newest reading of this company, without anything that no longer stands: a post since
    removed, a social page since removed by the team, a website that is no longer theirs."""
    found: dict[str, Any] = {}
    for run in db.scalars(
        select(ResearchRun)
        .where(ResearchRun.customer_id == customer.id, ResearchRun.analysis.is_not(None))
        .order_by(ResearchRun.created_at.desc())
        .limit(10)
    ):
        found = cast(dict[str, Any], (run.analysis or {}).get("highlights") or {})
        if found:
            break
    items = cast(list[dict[str, Any]], found.get("items") or [])
    if not items:
        return []
    ids = {k: [uuid.UUID(str(i["id"])) for i in items if i["source"] == k] for k in
           ("post", "page")}  # fmt: skip
    posts = {
        p.id: (p, platform)
        for p, platform in db.execute(
            select(SocialPost, SocialAccount.platform)
            .join(SocialAccount, SocialAccount.id == SocialPost.account_id)
            .where(
                SocialPost.id.in_(ids["post"]),
                SocialPost.removed_at.is_(None),
                SocialAccount.customer_id == customer.id,
                SocialAccount.status == "accepted",
                SocialAccount.account_type != "personal",
            )
        ).all()
    }
    site = customer.resolved_website if customer.website_status == "confirmed" else None
    pages = {
        s.id: s
        for s in db.scalars(
            select(Source).where(Source.id.in_(ids["page"]), Source.customer_id == customer.id)
        )
        if s.adapter in GOOGLE_ADAPTERS
        or s.adapter in LISTING_ADAPTERS
        or (s.adapter == WEBSITE_ADAPTER and same_site(s.final_url, site))
    }
    from app.social.urls import platform_name

    out: list[Highlight] = []
    for i in items:
        row_id = uuid.UUID(str(i["id"]))
        if i["source"] == "post":
            if row_id not in posts:
                continue
            post, platform = posts[row_id]
            url, where, at = post.permalink, platform_name(platform), post.posted_at
        else:
            page = pages.get(row_id)
            if page is None:
                continue
            url, at = page.final_url, None
            where = ("Google reviews" if page.adapter in GOOGLE_ADAPTERS
                     else "Yelp" if page.adapter == YELP_ADAPTER
                     else "Manta" if page.adapter in LISTING_ADAPTERS
                     else "Their website")  # fmt: skip
        out.append(Highlight(i["kind"], i["text"], i.get("say") or "", url, where, at))
    return out


def is_current(analysis: dict[str, Any]) -> bool:
    """This analysis was already read for what is new and attractive, by today's rules."""
    found = cast(dict[str, Any], analysis.get("highlights") or {})
    return found.get("version") == HIGHLIGHTS_VERSION
