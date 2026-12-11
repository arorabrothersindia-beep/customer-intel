"""Their posts in the Social Media block (D138): 4 or 5 of them, each with what it shows and
how it helps the call."""

import datetime as dt

from app.reports.quick import _why  # pyright: ignore[reportPrivateUsage]
from app.research.social_signals import Picture, SocialSignals, _shows, pick_pictures  # pyright: ignore[reportPrivateUsage]
from tests.test_quick import blocks
from tests.test_summary import full

AT = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)


def pic(n: int, shows: str = "A ring.", items: list[str] | None = None, likes: int = 10,
        shapes: list[str] | None = None, url: str = "") -> Picture:  # fmt: skip
    return Picture(url or f"https://www.instagram.com/p/x{n}/", AT, "Instagram", shows, likes,
                   items or [], shapes or [])  # fmt: skip


def test_what_a_post_shows_is_one_plain_sentence() -> None:
    # What the image reader saw wins over a caption of tags and emojis.
    assert _shows("💍✨ #bridal #love", "A halo engagement ring with an oval centre stone.") == (
        "A halo engagement ring with an oval centre stone."
    )
    # A caption's opening is read on until it says something.
    assert _shows("Fair trade. Every stone is traced to its mine. Shop now", "") == (
        "Fair trade. Every stone is traced to its mine."
    )
    assert _shows("Our pear studs in 14k yellow gold, made to order. Shop now", "") == (
        "Our pear studs in 14k yellow gold, made to order."
    )
    assert _shows("They last longer too. #lab", "") == ""  # too thin to show
    assert _shows("#tbt 🔥🔥", "") == ""  # nothing to say: the post is not shown


def test_posts_with_our_pieces_come_first_a_different_piece_each() -> None:
    found = [
        pic(1, items=["watches"], likes=900),
        pic(2, items=["studs"], likes=50),
        pic(3, items=["studs"], likes=80),
        pic(4, items=["engagement"], likes=20),
        pic(5, shows="", items=["tennis_bracelet"], likes=999),  # nothing to say about it
        pic(6, likes=300),
        pic(7, items=["pendants"], url="https://www.facebook.com/p/7", likes=500),
    ]
    got = [p.url.rstrip("/").rsplit("/", 1)[1] for p in pick_pictures(found)]
    # Our pieces first, the best liked of each piece, posts the page can show before the one it
    # can only link to; then the rest by likes. The post with nothing to say is left out.
    assert got == ["x3", "x4", "7", "x1", "x6"]


def test_each_post_says_how_it_helps_the_call() -> None:
    ours = ["Matching Pair Diamonds", "Pear Shape"]
    assert _why(pic(1, items=["studs"]), ours) == (
        "Studs sell in matched pairs: offer Matching Pair Diamonds."
    )
    assert _why(pic(2, items=["engagement"]), []) == (
        "Engagement rings need centre stones: ask who supplies them."
    )
    assert _why(pic(3, items=["watches"]), ours) == (
        "A watch post: ask which diamond pieces sell beside their watches."
    )
    assert _why(pic(5, items=["watches", "bracelets"]), ours).startswith("A watch post")
    assert _why(pic(4), ours).startswith("Mention it to show you follow their page")


def test_the_social_block_carries_the_posts_with_their_notes() -> None:
    social = SocialSignals(posts_read=3, pictures=[pic(1, items=["studs"]), pic(2)])
    two = blocks(full(), {"social": social, "products": ["Matching Pair Diamonds"]})[2]
    assert [(s.picture.url, s.why) for s in two.posts] == [
        ("https://www.instagram.com/p/x1/",
         "Studs sell in matched pairs: offer Matching Pair Diamonds."),
        ("https://www.instagram.com/p/x2/",
         "Mention it to show you follow their page, then ask what sells best now."),
    ]  # fmt: skip
    assert two.posts[0].picture.embed == "https://www.instagram.com/p/x1/embed/"
