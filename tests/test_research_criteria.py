"""Website research criteria (D108): what kind of business they are, finer product categories,
and openings in what they sell today that point to a sale, each resting on its quote."""

import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.reports.generate import PITCH_SYSTEM, build_prompt, claim_openings
from app.reports.view import FIELD_LABELS
from app.research import prompts
from app.research.jewelry import BUSINESS_KINDS, MAX_OPENINGS, jewelry_profile, openings
from app.research.profile_types import Evidenced
from app.web import routes_reports


def _item(text: str, snippet: str | None = None) -> Evidenced:
    return Evidenced(value=text, status="verified", source_url="https://x.test/", snippet=snippet)


def _keys(items: list[tuple[str, Evidenced]]) -> list[str]:
    return [o.key for o in openings(jewelry_profile(items))]


def test_the_extractor_asks_for_business_model_and_finer_categories() -> None:
    assert "business_model" in prompts.ClaimField.__args__
    text = prompts.EXTRACT_SYSTEM
    for words in ("manufacturer", "online-only store", "moissanite", "tennis", "melee",
                  "fancy shapes", "engaged couples", "conflict-free", "lead times"):  # fmt: skip
        assert words in text, words
    assert FIELD_LABELS["business_model"] == "Business type"


def test_business_kinds_come_from_their_words() -> None:
    profile = jewelry_profile([
        ("business_model", _item("Is a fine jewellery manufacturer with its own workshop.")),
        ("channel", _item("Sells through its online store and ships nationwide.")),
        ("business_model", _item("Buys estate jewellery and pre-owned watches.")),
    ])  # fmt: skip
    assert profile.kinds == ["manufacturer", "online", "pawn_estate"]
    # "manufacturer" reads as wholesale and "online store" as retail by their wording; with no
    # other quote for them they add nothing.
    assert "wholesale" not in profile.kinds
    assert "retail" not in profile.kinds
    assert len(profile.business) == 2  # the two business_model facts
    assert set(profile.kinds) <= set(BUSINESS_KINDS)


def test_a_broad_kind_with_its_own_quote_still_shows() -> None:
    profile = jewelry_profile([
        ("business_model", _item("Manufactures bridal rings.")),
        ("channel", _item("Sells wholesale to independent retailers.")),
        ("location", _item("Has two showrooms in Dallas.")),
    ])  # fmt: skip
    assert profile.kinds == ["manufacturer", "wholesale", "retail"]


def test_a_warranty_is_not_manufacturing() -> None:
    profile = jewelry_profile([
        ("service", _item("Offers free repairs for manufacturing defects for one year.")),
        ("service", _item("Honours the manufacturer\u2019s warranty on watches.")),
    ])  # fmt: skip
    assert profile.manufacturer == []
    assert profile.wholesale == []
    assert jewelry_profile([("product", _item("We manufacture rings."))]).kinds == ["manufacturer"]


def test_natural_only_is_an_opening_until_lab_grown_is_found() -> None:
    natural = ("product", _item("Sells GIA-certified natural diamonds."))
    assert _keys([natural])[0] == "natural_only"
    both = _keys([natural, ("product", _item("Also offers lab-grown diamonds."))])
    assert "natural_only" not in both
    assert "lab_grown" in both


def test_openings_read_the_offer() -> None:
    keys = _keys([
        ("product", _item("Sells moissanite engagement rings.")),
        ("service", _item("Offers custom design with CAD renderings.")),
        ("product", _item("Sells diamond tennis bracelets and eternity bands.")),
        ("product", _item("Offers oval and pear-shaped centre stones.")),
        ("signal", _item("Its best-selling ring is sold out with a waiting list.")),
    ])  # fmt: skip
    assert keys[:2] == ["simulants", "custom"]
    assert {"melee", "fancy", "supply", "bridal"} <= set(keys)
    assert "growth" not in keys  # sold out is a supply hint, not growth
    assert len(keys) <= MAX_OPENINGS


def test_a_negated_or_compared_mention_is_no_opening() -> None:
    assert _keys([("product", _item("We do not sell moissanite."))]) == []
    keys = _keys([("positioning", _item("Real diamonds, unlike moissanite."))])
    assert "simulants" not in keys


def test_growth_needs_a_current_signal_not_a_closing_one() -> None:
    assert _keys([("signal", _item("Opened a second showroom in 2026."))]) == ["growth"]
    assert _keys([("signal", _item("Store closing sale, everything must go."))]) == []
    assert _keys([("old_signal", _item("Opened a new store in 2023."))]) == []


def test_each_opening_carries_the_quote_it_rests_on() -> None:
    fact = _item("Offers bespoke engagement rings.", "Every ring is bespoke, made for you")
    [custom, bridal] = openings(jewelry_profile([("product", fact)]))
    assert (custom.key, bridal.key) == ("custom", "bridal")
    assert custom.evidence == [fact]
    assert custom.need


def _claim(text: str, field: str = "product", status: str = "verified") -> Any:
    return SimpleNamespace(status=status, field=field, text=text, stale=False,
                           observed_at=None)  # fmt: skip


def test_the_pitch_gets_openings_with_the_fact_ids_behind_them() -> None:
    profile = SimpleNamespace(
        offering="Lab-grown diamonds", segments="Jewellers", proof_points="",
        products=[{"ref": "LGD-1", "name": "Melee", "description": "Small stones"}],
    )  # fmt: skip
    claims = {
        "C1": _claim("Sells natural diamond engagement rings."),
        "C2": _claim("Retailer, custom design segment.", field="erp"),  # our notes: no part
        "C3": _claim("Sells diamond tennis bracelets."),
    }
    found = {o.key: ids for o, ids in claim_openings(claims)}
    assert found["natural_only"] == ["C1"]
    assert found["melee"] == ["C3"]
    assert "custom" not in found
    prompt = build_prompt(claims, profile)  # pyright: ignore[reportArgumentType]
    assert prompt.index("<openings>") < prompt.index("<customer_facts>")
    assert "- Natural diamonds, no lab-grown found: " in prompt
    assert "(facts C3)" in prompt
    assert "Openings are hints" in PITCH_SYSTEM
    assert "never read out" in PITCH_SYSTEM


def test_no_openings_no_block() -> None:
    profile = SimpleNamespace(offering="x", segments="y", proof_points="", products=[])
    prompt = build_prompt({"C1": _claim("Has a parking lot.")}, profile)  # pyright: ignore[reportArgumentType]
    assert "<openings>" not in prompt


def test_the_trade_card_lists_business_and_openings(monkeypatch: pytest.MonkeyPatch) -> None:
    jewelry = jewelry_profile([
        ("business_model", _item("Is a family-run retail jeweller.")),
        ("product", _item("Sells moissanite rings.", "Moissanite rings from $499")),
    ])  # fmt: skip

    def fake_profile(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(jewelry=jewelry)

    monkeypatch.setattr(routes_reports, "build_profile", fake_profile)
    customer = SimpleNamespace(website_status="none", resolved_website=None)
    card = routes_reports.trade_card(None, customer, uuid.uuid4())  # pyright: ignore[reportArgumentType]
    assert card["kinds"] == ["Retail jeweller"]
    assert card["labels"] == ["Moissanite", "Retail"]
    [opening] = cast(list[dict[str, Any]], card["openings"])
    assert opening["title"] == "Sells moissanite or simulants"
    assert opening["quote"] == "Moissanite rings from $499"


def test_stocked_designer_brands_are_not_their_own_designs() -> None:
    stocked = jewelry_profile([
        ("brand", _item("Carries designer brands such as Roberto Coin.")),
        ("product", _item("A ring designed by Tacori.")),
    ])  # fmt: skip
    assert stocked.designer == []
    own = jewelry_profile([("business_model", _item("Our in-house designers create every piece."))])
    assert "designer" in own.kinds


def test_an_online_jeweller_and_coloured_diamonds_are_found() -> None:
    profile = jewelry_profile([
        ("business_model", _item("The business is an online diamond jeweller.")),
        ("product", _item("Sells coloured diamonds in yellow and pink.")),
    ])  # fmt: skip
    assert "online" in profile.kinds
    assert "fancy" in _keys([("product", _item("Sells coloured diamonds in yellow and pink."))])


def test_a_sale_is_a_signal_but_not_growth() -> None:
    assert _keys([("signal", _item("Black Friday sale ends Wednesday."))]) == []
    assert _keys([("signal", _item("Is hiring a bench jeweller."))]) == ["growth"]
    assert _keys([("signal", _item("Launched a new bridal collection."))]) == ["bridal", "growth"]


def test_estate_sellers_read_as_estate_and_pre_owned() -> None:
    assert BUSINESS_KINDS["pawn_estate"] == "Estate and pre-owned"
