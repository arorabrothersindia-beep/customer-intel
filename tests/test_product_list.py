"""The products list on the Products page: one product per line, a copied header is skipped."""

import pytest

from app.reports.profile import ProfileError, parse_products


def test_a_header_line_copied_from_a_spreadsheet_is_not_a_product() -> None:
    products = parse_products(
        "REF | Name | Description | Price tier\n"
        "LGD-001 | Round Solitaire Diamonds | Loose round brilliant lab-grown diamonds | Premium\n"
        "MEL-001 | Round Melee Diamonds | Small round diamonds for settings | Budget\n"
    )
    assert [p["ref"] for p in products] == ["LGD-001", "MEL-001"]
    assert products[0]["tier"] == "Premium"


def test_only_the_first_line_can_be_a_header() -> None:
    products = parse_products("LGD-001 | Rings | Lab-grown rings\nREF | Name | Description\n")
    assert [p["ref"] for p in products] == ["LGD-001", "REF"]


def test_a_header_alone_is_no_products() -> None:
    with pytest.raises(ProfileError, match="at least one product"):
        parse_products("REF | Name | Description | Price tier\n")


def test_a_product_named_like_a_header_word_still_counts() -> None:
    assert parse_products("REF-1 | Name tags | Engraved tags")[0]["ref"] == "REF-1"
