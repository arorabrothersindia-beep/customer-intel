"""Which pieces a jeweller posts about, item by item (D130)."""

import pytest

from app.research.post_items import count_items, items_in


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Our round diamond studs, 1 to 6 carats", ["studs"]),
        ("A 17ct tennis necklace", ["tennis_necklace"]),
        ("A tennis necklace and a lariat", ["tennis_necklace"]),  # one necklace post, said once
        ("Two tennis bracelets and a watch", ["tennis_bracelet", "watches"]),
        ("Engaged this season? Tag us. #engagementring", ["engagement"]),
        ("A stunning pink diamond ring", ["rings"]),  # a ring, not a wedding band
        ("A custom diamond band for a client", ["bands"]),
        ("Do we like the same sport? Tennis anyone?", []),  # tennis alone is not jewellery
        ("Drop earrings and studs", ["studs"]),  # the narrower one says it
        ("Happy Thanksgiving from all of us", []),
    ],
)
def test_items_in_a_post(text: str, found: list[str]) -> None:
    assert items_in(text) == found


def test_counts_shapes_and_the_best_response_against_each_platforms_own_average() -> None:
    posts = [
        *(("Oval studs", "https://i.test/s", 100, "instagram") for _ in range(4)),
        *(("Tennis bracelet", "https://y.test/t", 6, "youtube") for _ in range(2)),
        ("Emerald cut pendant", "https://i.test/p", 100, "instagram"),
        ("Hello", "https://y.test/h", 1, "youtube"),
    ]
    got = count_items(posts)
    assert [(i.label, i.posts) for i in got.items] == [
        ("Stud earrings", 4), ("Tennis bracelets", 2), ("Pendants and necklaces", 1),
    ]  # fmt: skip
    assert got.shapes == [("Oval", 4), ("Emerald cut", 1)]
    # Six likes is a lot on their YouTube, where the average is under five.
    assert got.best is not None
    assert got.best.label == "Tennis bracelets"


def test_no_best_response_when_nothing_stands_out() -> None:
    posts = [("Oval studs", "u", 10, "instagram"), ("A pendant", "u", 10, "instagram")] * 2
    assert count_items(posts).best is None
    assert count_items([]).items == []
