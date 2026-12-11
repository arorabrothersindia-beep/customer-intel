"""The call in 5 to 10 points (D129): the attractive ones first, nothing that the page above does
not say, and enough to go by even when little was found."""

import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import Report
from app.pii.crypto import PiiCipher
from app.reports.quick import quick
from app.reports.summary import SumPoint, as_text
from app.research.highlights import Highlight
from app.research.post_items import count_items
from app.research.social_signals import SocialSignals
from app.web.routes_reports import strengths
from tests.factories import add_user, seed_tenant
from tests.test_quick import NOW, cited, view
from tests.test_reports_e2e import (
    PitchModel,
    _client,  # pyright: ignore[reportPrivateUsage]
    run_pipeline,
    save_profile_via_ui,
    seed_customer_with_claims,
)

OURS = ["Product variety: many shapes.", "Founders have more than 30 years of experience."]


def seen(kind: Any, text: str, say: str = "", days: int = 5) -> Highlight:
    return Highlight(kind, text, say, "https://i.test/p", "Instagram",
                     NOW - dt.timedelta(days=days))  # fmt: skip


def feed() -> SocialSignals:
    """Ten posts: six with studs, three with pendants; the stud posts get the most likes."""
    posts = [*(("Round diamond studs", f"https://i.test/s{i}", 90, "instagram") for i in range(6)),
             *(("A pear pendant", f"https://i.test/p{i}", 10, "instagram") for i in range(3)),
             ("Happy holidays", "https://i.test/h", 10, "instagram")]  # fmt: skip
    return SocialSignals(posts_read=10, pieces=count_items(posts))


def points(v: Any, **trade: Any) -> list[SumPoint]:
    return quick(v, trade, now=NOW).summary


def full(**kw: Any) -> Any:
    need = {"need": cited("They probably need loose pear stones.", 1),
            "question": cited("Who supplies you today?", 1)}  # fmt: skip
    base: dict[str, Any] = {
        "value_proposition": cited("You make rings to order, and we supply loose stones.", 2),
        "likely_needs": [need], "close": cited("Could I send you a quotation?", 3),
        "objections": [{"objection": "We have a supplier.", "response": "Use us as a second."}],
        "assessment": {"offers": [{"name": "Pear Diamonds"}, {"name": "Melee"}]},
        "accounts": [SimpleNamespace(platform="instagram", url="https://i.test", followers=900)],
        "stats": {"instagram": {"posts_per_month": 4, "last_post": NOW.isoformat()}},
    }  # fmt: skip
    return view(**{**base, **kw})


def test_the_attractive_points_come_first_and_the_rest_makes_the_talk_easy() -> None:
    got = points(
        full(), kinds=["Retail jeweller"], labels=["Bridal"], social=feed(),
        highlights=[
            seen("new", "Posted a pair of round studs.", "Which studs sell best?", 1),
            seen("new", "Held a watch launch party.", "How did the launch party go?", 9),
            seen("special", "Offers rings in many metals.", "Which metal is asked for most?"),
            seen("special", "Family-owned since 1980.", "How has the trade changed?"),
        ],
    )  # fmt: skip
    assert [p.label for p in got] == [
        "Their news", "Admire this", "Why us", "Who they are", "Their posts", "They may need",
        "Offer them", "Ask", "If they say", "Finish with",
    ]  # fmt: skip
    assert [p.hook for p in got] == [True] * 3 + [False] * 7
    # The more interesting one, not the newest: people like to talk about their launch.
    assert (got[0].text, got[0].say) == (
        "Held a watch launch party.", "How did the launch party go?",
    )  # fmt: skip
    assert got[1].text == "Family-owned since 1980."
    assert got[2].spoken
    assert got[3].text == "Retail jeweller in New York, NY. They sell bridal."
    assert got[4].text == (
        "They post most about stud earrings and pendants and necklaces. Their stud posts get the "
        "most likes and comments."
    )
    assert (
        got[4].say
        == "Most of your posts are stud earrings. Which sizes and shapes sell best for you?"
    )
    assert "follower" not in as_text("Acme", got)
    assert got[5].text == "Loose pear stones."
    assert got[6].text == "Pear Diamonds, Melee."
    assert (got[8].text, got[8].say) == ("“We have a supplier.”", "Use us as a second.")
    assert got[9].spoken


@pytest.mark.parametrize("score", [72, None])
def test_there_are_at_least_five_even_when_nothing_was_found(score: int | None) -> None:
    got = points(view(score=score), strengths=OURS)
    assert 5 <= len(got) <= 10
    assert [(p.label, p.text) for p in got[:2]] == [
        ("Our strength", "Founders have more than 30 years of experience."),
        ("Our strength", "Product variety: many shapes."),
    ]
    assert len({p.text for p in got}) == len(got)  # nothing twice


def test_a_careers_page_or_where_they_are_is_nothing_to_open_with() -> None:
    v = full(
        value_proposition=None,
        personal_points=[cited("Your business is based in New York.", 4),
                         cited("Your Hue Collection uses pink sapphires.", 5),
                         cited("Do you sell sapphires?", 6)],
    )  # fmt: skip
    got = points(v, highlights=[seen("new", "Their website has a careers or hiring page.")])
    hooks = [p for p in got if p.hook]
    assert [(p.label, p.text) for p in hooks] == [
        ("Tell them", "Your Hue Collection uses pink sapphires.")
    ]


def test_the_question_is_not_the_one_already_said() -> None:
    v = full(discovery_questions=[cited("Who supplies your pink stones?", 8)])
    got = points(v, highlights=[seen("new", "Ran a sale.", "Who supplies you today?")])
    assert next(p for p in got if p.label == "Ask").text == "Who supplies your pink stones?"


def test_names_are_said_only_when_the_contact_was_asked_for() -> None:
    v = full(close=cited("Shall we meet, [contact]?", 3))
    assert points(v)[-1].text == "Shall we meet, there?"
    q = quick(v, {}, contact=SimpleNamespace(contact_name="Sam Sample"), now=NOW)
    assert q.summary[-1].text == "Shall we meet, Sam?"


def test_the_copied_text_reads_as_a_message() -> None:
    text = as_text("Acme", [SumPoint("Their news", "Ran a sale.", "How did it go?", refs=[4]),
                            SumPoint("Ask", "Which sizes?", spoken=True)])  # fmt: skip
    assert (
        text
        == "Acme\n\n1. Their news: Ran a sale.\n   Say: “How did it go?”\n2. Ask: “Which sizes?”"
    )


def test_our_strengths_are_the_product_profiles_own_lines() -> None:
    profile: Any = SimpleNamespace(
        proof_points="1. IGI: certified stones.\n- Office in New York\n\nx"
    )
    assert strengths(profile) == ["IGI: certified stones.", "Office in New York"]
    assert strengths(None) == []


@pytest.mark.usefixtures("db_clean")
def test_it_is_at_the_bottom_of_the_dashboard_and_of_the_company_page(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    assert save_profile_via_ui(_client("admin@lgd.test")) == 303
    run_pipeline(PitchModel())
    with system_session() as db:
        assert db.scalars(select(Report)).one().pitch
    add_user(seed, "rep@lgd.test", "rep")
    for page in (f"/dashboard?company={customer_id}", f"/customers/{customer_id}/report"):
        text = _client("rep@lgd.test").get(page).text
        assert text.count('id="call-sum-title"') == 1, page
        assert text.index('id="fb-4"') < text.index('id="call-sum-title"')  # under the blocks
        part = text.split('id="call-sum-title"')[1].split("</section>")[0]
        assert 5 <= part.count("<li") <= 10
        assert part.index('class="is-hook"') < part.index("<li>")  # the attractive ones first
        assert 'data-copy="call-sum-text"' in part
        assert "Secretname" not in part


def test_the_social_block_is_about_the_pieces_not_the_followers() -> None:
    from tests.test_quick import blocks, said

    v = full()
    two = said(
        blocks(v, {"social": feed(), "products": ["Matching Pair Diamonds", "Pear Shape"]})[2]
    )
    # Five lines for a cold call (D138): facts first, then what we make of them.
    assert list(two) == [
        "Activity", "Promoting now", "Best response", "Business opportunity", "Talking point",
    ]  # fmt: skip
    assert two["Promoting now"] == [
        "They post most about stud earrings (6 of 10) and pendants and necklaces (3 of 10)."
    ]
    assert two["Best response"] == ["Their stud posts get the most likes and comments."]
    assert two["Business opportunity"] == [
        "Studs sell in matched pairs: offer Matching Pair Diamonds.",
        "A pendant needs one good centre stone: offer Pear Shape.",
    ]
    assert two["Talking point"] == [
        "Most of your posts are stud earrings. Which sizes and shapes sell best for you?"
    ]
    assert not any("follower" in line for lines in two.values() for line in lines)


def test_most_is_said_only_of_what_they_post_most() -> None:
    from tests.test_quick import blocks, said

    posts = [*(("A new watch", f"https://i.test/w{i}", 10, "instagram") for i in range(6)),
             *(("A gold bracelet", f"https://i.test/b{i}", 10, "instagram") for i in range(5)),
             ("Hello", "https://i.test/h", 10, "instagram")]  # fmt: skip
    social = SocialSignals(posts_read=12, pieces=count_items(posts))
    two = said(blocks(full(), {"social": social})[2])
    assert two["Talking point"] == [
        "You post a lot of bracelets and bangles. Which diamond sizes do you set in them?"
    ]
