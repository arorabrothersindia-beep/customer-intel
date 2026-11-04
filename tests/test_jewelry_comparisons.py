"""What a business compares itself with is not what it sells: "cheaper than natural diamonds"
raises no natural-diamond flag, so a lab-grown maker is not read as dealing in both."""

from app.research.jewelry import JewelryProfile, jewelry_profile
from app.research.profile_types import Evidenced


def profile(*texts: str) -> JewelryProfile:
    items = [
        ("product", Evidenced(value=t, status="verified", source_url=None, snippet=None))
        for t in texts
    ]
    return jewelry_profile(items)


def test_a_comparison_raises_no_flag() -> None:
    assert not profile(
        "Our stones are 25 to 30 percent cheaper than natural diamonds"
    ).natural_diamonds
    assert not profile("An ethical alternative to mined diamonds").natural_diamonds
    assert not profile("Lab-grown vs. natural diamonds: what to know").natural_diamonds
    assert not profile("We compare favourably, unlike earth-mined diamonds").natural_diamonds
    assert not profile("Brighter, more affordable than mined diamonds").natural_diamonds


def test_a_quantity_or_a_plain_mention_still_counts() -> None:
    assert profile("We stock more than 500 natural diamonds").natural_diamonds
    assert profile("Certified natural diamonds and fine jewellery").natural_diamonds
    assert profile("Better prices on natural diamonds").natural_diamonds  # "than" is not there


def test_a_lab_grown_maker_who_compares_is_lab_grown_only() -> None:
    p = profile(
        "ABD manufactures CVD and HPHT lab-grown diamonds",
        "Its lab-grown diamonds are 25 to 30 percent cheaper than natural diamonds",
    )
    assert p.diamond_type == "lab_grown"
    both = profile("We sell lab-grown diamonds", "We also sell natural diamonds")
    assert both.diamond_type == "both"


def test_the_flag_survives_when_another_mention_is_plain() -> None:
    p = profile("Cheaper than natural diamonds, and we buy natural diamonds from the trade")
    assert p.natural_diamonds
