"""Jewellery-trade flags from checked facts: each one cites the claim it rests on."""

from app.research.jewelry import jewelry_profile, price_tier
from app.research.profile_types import Evidenced


def _item(text: str, snippet: str | None = None) -> Evidenced:
    return Evidenced(value=text, status="verified", source_url="https://x.test/", snippet=snippet)


def test_topics_are_flagged_with_their_evidence() -> None:
    bridal = _item("Sells engagement rings and wedding bands.")
    lab = _item("Offers lab-grown diamonds.", "IGI certified lab grown diamonds")
    loose = _item("Sells loose diamonds.")
    watches = _item("Is an authorised Rolex dealer.")
    trade = _item("Works with retailers on memo.")
    stores = _item("Has three showrooms in New Jersey.")
    brand = _item("Carries Tacori.")
    signal = _item("Opened a new store in Hoboken in 2026.")
    profile = jewelry_profile([
        ("product", bridal), ("product", lab), ("product", loose), ("product", watches),
        ("b2b_terms", trade), ("location", stores), ("brand", brand), ("activity", signal),
    ])  # fmt: skip

    assert profile.bridal == [bridal]
    assert profile.lab_grown == [lab]
    assert profile.loose_diamonds == [loose]
    assert profile.watches == [watches]
    assert trade in profile.b2b_terms
    assert profile.store_count == [stores]
    assert profile.brands == [brand]
    assert profile.signals == [signal]
    assert profile.diamond_type == "lab_grown"
    assert profile.business_model == "retail"  # showrooms, a store; nothing says wholesale


def test_lab_grown_and_natural_is_both_and_wholesale_plus_retail_is_both() -> None:
    profile = jewelry_profile([
        ("product", _item("Sells natural diamonds and lab-grown diamonds.")),
        ("channel", _item("Sells wholesale to the trade and through its retail store.")),
    ])  # fmt: skip
    assert (profile.diamond_type, profile.business_model) == ("both", "both")


def test_nothing_found_is_empty_not_no() -> None:
    profile = jewelry_profile([("other", _item("Founded in 1985."))])
    assert profile.is_empty()
    assert profile.diamond_type is None
    assert profile.price_tier is None


def test_price_tier_from_stated_prices_then_wording() -> None:
    assert price_tier([_item("Rings from $450 to $900.")]) == "budget"
    assert price_tier([_item("Engagement rings start at $2,500.")]) == "mid"
    assert price_tier([_item("Pieces priced at $12k and up.")]) == "luxury"
    assert price_tier([_item("Get $5 off your first order.")]) is None  # not a product price
    assert price_tier([_item("Luxury high-end bridal salon.")]) == "luxury"
    assert price_tier([_item("Affordable everyday jewellery.")]) == "budget"


def test_watch_as_a_verb_is_not_watches() -> None:
    profile = jewelry_profile([("activity", _item("Posts videos asking fans to watch live."))])
    assert profile.watches == []
