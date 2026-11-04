"""Fact ids never reach the spoken pitch text (Haiku wrote "(C1, C3)" into 4 of 6 pitches)."""

from types import SimpleNamespace
from typing import Any, cast

from app.models import Claim
from app.reports.generate import Cited, _Validator, untag  # pyright: ignore[reportPrivateUsage]


def test_tags_are_removed_and_their_ids_kept() -> None:
    assert untag("You carry Gurhan and Judith Ripka (C1, C3).") == (
        "You carry Gurhan and Judith Ripka.",
        ["C1", "C3"],
    )
    assert untag("A wholesale buyer (C2) , so volume pricing [c4] .") == (
        "A wholesale buyer, so volume pricing.",
        ["C2", "c4"],
    )
    assert untag("Repair and setting (C15 and C10) are steady.")[1] == ["C15", "C10"]


def test_ordinary_brackets_stay() -> None:
    assert untag("Open Monday to Saturday (10am-6pm).") == (
        "Open Monday to Saturday (10am-6pm).",
        [],
    )


def test_a_tag_in_the_text_counts_as_a_citation() -> None:
    fact = SimpleNamespace(status="verified", field="products", text="Sells loose stones.")
    claims = cast(dict[str, Claim], {"C1": cast(Any, fact)})
    check = _Validator(claims, None)

    line = check.cited("talking_points", Cited(text="You sell loose stones (C1).", claims=[],
                                               factual=True))  # fmt: skip

    assert line == {"text": "You sell loose stones.", "claims": ["C1"]}
