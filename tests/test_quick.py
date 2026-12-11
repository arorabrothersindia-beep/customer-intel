"""Luke's five points in a salesperson's words (D123, D125): short, whole lines, nothing made up,
nothing said twice, and a question to ask for what was not found."""

import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest

from app.models import Customer
from app.reports.quick import HEADINGS, Block, quick, short
from app.research.highlights import Highlight

NOW = dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC)


def cited(text: str, *refs: int, own: bool = True) -> Any:
    return SimpleNamespace(text=text, refs=list(refs), own=own)


def view(**kw: Any) -> Any:
    customer = Customer(company_name="Acme", city="New York", region="NY", country="US",
                        priority_score=kw.pop("score", 72), segment="Wholesalers")  # fmt: skip
    base: dict[str, Any] = {
        "customer": customer, "summary": None, "opener": None, "personal_points": [],
        "likely_needs": [], "discovery_questions": [], "objections": [], "close": None,
        "assessment": None, "opportunities": [], "claims_by_field": {}, "accounts": [],
        "stats": {}, "objective": None, "value_proposition": None, "advantages": [],
    }  # fmt: skip
    return SimpleNamespace(**{**base, **kw})


def blocks(v: Any, trade: dict[str, Any] | None = None, **kw: Any) -> dict[int, Block]:
    return {b.n: b for b in quick(v, trade or {}, now=NOW, **kw).blocks}


def said(block: Block) -> dict[str, list[str]]:
    return {p.label: [*p.chips, *(line.text for line in p.lines)] for p in block.points}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Short line.", "Short line."),
        ("First sentence here. " + "Second sentence that is long enough to go over the limit. " * 3,
         "First sentence here."),
        ("They need a steady source of matched stones, since their custom minimums suggest that "
         "loose stones are chosen for each design they make.",
         "They need a steady source of matched stones."),
        ("x" * 200, "x" * 200),  # one long word stays whole rather than being cut
    ],
)  # fmt: skip
def test_a_line_is_never_cut_in_the_middle(text: str, expected: str) -> None:
    assert short(text) == expected
    assert "…" not in short(text)


def fact(text: str, number: int = 1, **kw: Any) -> Any:
    base: dict[str, Any] = {"status": "verified", "basis": "text", "stale": False,
                            "observed_at": None}  # fmt: skip
    return SimpleNamespace(text=text, number=number, **{**base, **kw})


def test_what_was_not_found_becomes_a_question_and_is_never_filled_in() -> None:
    found = blocks(view())
    assert list(found) == [1, 2, 3, 4]  # all four are there for every company (D139)
    assert not found[1].points
    assert "What sells best for you right now?" in found[1].missing
    assert found[2].missing == [
        "Which social page do you use most with your customers?",
        "Which pieces sell best for you right now?",
    ]
    assert said(found[3]) == {
        "With us": ["No order from us yet."],
        "Your mindset": ["You are a guest. Be curious about their work first, sell second."],
    }
    assert "Who supplies your diamonds today?" in found[4].missing
    known = blocks(view(claims_by_field={"Diamond sourcing": [fact("Buys from Antwerp.")]}))
    assert "Who supplies your diamonds today?" not in known[4].missing


def test_new_and_special_come_from_what_was_read_and_are_not_repeated_below() -> None:
    def seen(kind: Any, text: str, days: int | None = 5) -> Highlight:
        at = NOW - dt.timedelta(days=days) if days is not None else None
        return Highlight(kind, text, "How did it go?", "https://i.test/p/1", "Instagram", at)

    v = view(
        claims_by_field={"Recent activity": [fact("Held a watch launch party in October.")]},
        accounts=[SimpleNamespace(platform="instagram", url="https://i.test", followers=118520)],
    )
    trade = {"google": {"rating": 5, "rating_count": 253, "url": "https://g.test"},
             "highlights": [
                 seen("new", "Runs a Black Friday sale.", 12),
                 seen("new", "Held a launch party for watches in October.", 3),
                 seen("new", "Opened a second shop.", 200),
                 seen("special", "Family-owned since 1980.", None),
                 seen("posts", "Shows necklaces in layers."),
             ]}  # fmt: skip
    q = quick(v, trade, now=NOW)
    # The newest first; what is more than four months old is no longer news.
    assert [x.text for x in q.new] == [
        "Held a launch party for watches in October.", "Runs a Black Friday sale.",
    ]  # fmt: skip
    assert q.new[0].say == "How did it go?"
    assert [x.text for x in q.special] == [
        "Family-owned since 1980.",
        "Google customers give them 5 of 5 stars (253 reviews).",  # no follower counts (D130)
    ]
    found = {b.n: said(b) for b in q.blocks}
    assert found[2]["Promoting now"] == ["Shows necklaces in layers."]
    assert "Lately" not in found[4]  # the party is on top already


def test_a_company_read_before_that_shows_its_dated_and_proudest_facts() -> None:
    day = NOW - dt.timedelta(days=20)
    v = view(claims_by_field={
        "Recent activity": [fact("Opened a showroom in Dubai.", 4, observed_at=day),
                            fact("Won a design prize.", 5, observed_at=day, status="inferred"),
                            fact("Ran a spring sale.", 6, observed_at=day, stale=True)],
        "Certifications": [fact("Stones are GIA certified.", 7)],
        "What customers say": [fact("Google rating is 5 from 253 reviews.", 8)],
    })  # fmt: skip
    q = quick(v, {}, now=NOW)
    assert [(x.text, x.refs, x.at) for x in q.new] == [("Opened a showroom in Dubai.", [4], day)]
    assert [(x.text, x.refs) for x in q.special] == [("Stones are GIA certified.", [7])]


def test_the_mindset_follows_what_is_known() -> None:
    def mind(trade: dict[str, Any], v: Any = None) -> str:
        return said(blocks(v or view(), trade)[3])["Your mindset"][0]

    assert "second source" in mind({"labels": ["Lab-grown", "Custom work"]})
    assert "are the trade" in mind({"kinds": ["Wholesaler"], "labels": []})
    assert "make to order" in mind({"labels": ["Custom work"]})
    old = view()
    old.customer.last_sale_on = dt.date(2025, 3, 1)
    assert mind({"labels": ["Lab-grown"]}, old).startswith("They know us.")


def test_the_five_blocks_in_lukes_order_with_his_headings() -> None:
    claim = fact("Their rings are GIA certified.", 7, status="inferred")
    stats = {"instagram": {"posts_per_month": 7.3, "last_post": "2026-11-27T10:00:00+00:00"}}
    insta = SimpleNamespace(platform="instagram", url="https://i.test", followers=33360)
    x = SimpleNamespace(platform="x", url="https://x.test", followers=None)
    v = view(
        summary=cited("Acme makes bridal jewellery in New York.", 1), accounts=[insta, x],
        stats=stats, claims_by_field={"Certifications": [claim]},
        opener=cited("Hello [contact], I saw your bridal line.", 2),
        objections=[{"objection": "We have a supplier.", "response": "Happy to be a second."}],
        assessment={"potential": "high", "priority": "medium", "capacity": "unknown",
                    "priority_reason": cited("Bridal orders are active.", 3), "offers": [
                        {"name": "Round Solitaire Diamonds",
                         "reason": cited("They sell solitaire rings.", 4)}, {"name": "Melee"}],
                    "repeat_level": "unknown", "findings": [
                        {"key": "suppliers", "label": "Suppliers", "status": "not_available",
                         "points": []}]},
    )  # fmt: skip
    trade = {"kinds": ["Wholesaler", "Custom maker"], "labels": ["Bridal", "Wholesale"],
             "site": "https://www.acme.test/", "google": {"rating": 4.9, "rating_count": 124},
             }  # fmt: skip
    q = quick(v, trade, now=NOW)
    assert [b.title for b in q.blocks] == list(HEADINGS)
    assert q.headline == "Acme makes bridal jewellery in New York."
    one, two, three, four = (said(b) for b in q.blocks)
    # How they trade is not something they sell.
    assert one["What they do"] == ["Wholesaler and custom maker in New York, NY. They sell bridal."]
    assert one["Offer first"] == ["Round Solitaire Diamonds: They sell solitaire rings."]
    assert two["Activity"] == [
        "Instagram: active, about 7 posts a month, last post 27 Nov 2026.",
        "Also on X; posts not read.",
    ]  # fmt: skip
    assert three["Start with"] == ["Hello there, I saw your bridal line."]
    assert three["If they say"] == ["We have a supplier."]
    assert four["Google rating"] == ["4.9 stars from 124 reviews."]
    assert four["Certificates"] == ["Their rings are GIA certified."]
    assert "Who supplies your diamonds today?" in q.blocks[3].missing


def test_a_quiet_profile_is_called_quiet() -> None:
    stats = {"youtube": {"posts_per_month": 0, "last_post": "2023-11-28T10:00:00+00:00"}}
    account = SimpleNamespace(platform="youtube", url="https://y.test", followers=None)
    two = blocks(view(accounts=[account], stats=stats))[2]
    assert said(two) == {"Activity": ["YouTube: quiet, last post 28 Nov 2023."]}


def test_names_are_said_only_when_the_contact_was_asked_for() -> None:
    v = view(opener=cited("Hello [contact], good morning.", 1))
    assert said(blocks(v)[3])["Start with"] == ["Hello there, good morning."]
    contact = SimpleNamespace(contact_name="Sam Sample")
    assert said(blocks(v, contact=contact)[3])["Start with"] == ["Hello Sam, good morning."]


def test_questions_and_needs_are_short_and_limited() -> None:
    needs = [{"need": cited(f"They probably need item {i}.", i), "question": cited(f"Q{i}?", i)}
             for i in range(4)]  # fmt: skip
    asks = ["Which shapes?", "Which sizes?", "Which metals?", "Which colours?"]
    v = view(likely_needs=needs, discovery_questions=[cited(q, 9) for q in asks])
    found = blocks(v)
    three = said(found[3])
    assert three["They may need"] == ["Item 0.", "Item 1.", "Item 2."]
    assert said(found[1])["Open with"] == ["Which shapes?"]  # point 1 opens with it (D137)
    assert three["Ask"] == ["Q0?", "Q1?", "Which sizes?", "Which metals?"]


def test_point_one_is_five_lines_for_a_cold_call_with_facts_and_ideas_apart() -> None:
    """D137: what they do, one thing to mention, the opportunity, what to offer and why, and how
    to open, each one or two sentences; what their site shows is Confirmed, the rest Opportunity."""
    site = Highlight("special", "Every ring is designed and cast in their own Queens workshop.",
                     "How long does a custom ring take from sketch to finished piece?",
                     "https://acme.test/about", "their website", None)  # fmt: skip
    post = Highlight("special", "Their Instagram shows only oval stones.", "Why ovals?",
                     "https://i.test/p", "Instagram", None)  # fmt: skip
    v = view(
        discovery_questions=[cited("Who casts your rings today?", 9)],
        assessment={"offers": [{"name": "Oval Diamonds",
                                "reason": cited("Their custom rings use oval centre stones.", 5)}]},
    )  # fmt: skip
    trade = {
        "kinds": ["Custom maker"], "labels": ["Bridal", "Fine jewellery", "Retail"],
        "highlights": [post, site],
        "openings": [{"title": "Makes custom or made-to-order pieces",
                      "need": "Custom work needs loose stones to order, matched to each design.",
                      "url": "https://acme.test/custom", "inferred": False}],
    }  # fmt: skip
    one = blocks(v, trade)[1]
    assert [(p.label, p.tag) for p in one.points] == [
        ("What they do", "Confirmed"), ("Mention this", "Confirmed"),
        ("Business opportunity", "Opportunity"), ("Offer first", "Opportunity"),
        ("Open with", ""),
    ]  # fmt: skip
    got = said(one)
    assert got["What they do"] == [
        "Custom maker in New York, NY. They sell bridal and fine jewellery."
    ]
    assert got["Mention this"] == ["Every ring is designed and cast in their own Queens workshop."]
    assert got["Business opportunity"] == [
        "Makes custom or made-to-order pieces. Custom work needs loose stones to order, matched "
        "to each design."
    ]
    assert got["Offer first"] == ["Oval Diamonds: Their custom rings use oval centre stones."]
    # The question their site prompts, said once: not again under Ask in point 4.
    assert got["Open with"] == ["How long does a custom ring take from sketch to finished piece?"]
    assert all(len(line) <= 200 for lines in got.values() for line in lines)
    assert not one.missing


def test_what_point_one_calls_confirmed_is_only_the_fact() -> None:
    """A call plan line may end with what to make of it; Confirmed keeps only the fact."""
    v = view(personal_points=[
        cited("Your store has been in business for 25 years, a milestone worth recognising.", 4),
    ])  # fmt: skip
    assert said(blocks(v)[1])["Mention this"] == ["Your store has been in business for 25 years."]


def test_point_one_opens_with_a_question_from_their_site_and_never_guesses() -> None:
    v = view(discovery_questions=[cited("Do you stock lab-grown?", 3, own=False),
                                  cited("Who sets your melee?", 4)])  # fmt: skip
    found = blocks(v, {"labels": ["Bridal"]})
    got = said(found[1])
    assert got == {"What they do": ["They sell bridal."], "Open with": ["Who sets your melee?"]}
    assert "What is hardest for you to source right now?" in found[1].missing
    assert "Who sets your melee?" not in said(found[3]).get("Ask", [])
