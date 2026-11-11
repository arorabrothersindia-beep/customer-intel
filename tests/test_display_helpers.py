"""Small display helpers: platform names as the platforms write them, plurals in text stored
before it was pluralised properly, and dates in words."""

import datetime as dt

import pytest

from app.fmt import inr, local, name_case
from app.research.jewelry import TRADE_TONES, TRADE_TOPICS
from app.social.urls import platform_name
from app.web.deps import day, jewel, place, readable


@pytest.mark.parametrize(
    ("raw", "shown"),
    [("youtube", "YouTube"), ("linkedin", "LinkedIn"), ("tiktok", "TikTok"), ("x", "X"),
     ("instagram", "Instagram"), ("Facebook", "Facebook"), ("pinterest", "Pinterest"), (None, "")],
)  # fmt: skip
def test_platform_names(raw: str | None, shown: str) -> None:
    assert platform_name(raw) == shown


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ("1 social profile(s) awaiting review", "1 social profile awaiting review"),
        ("2 social profile(s) awaiting review", "2 social profiles awaiting review"),
        ("20 verified fact(s) found online", "20 verified facts found online"),
        ("1 verified fact(s) found online", "1 verified fact found online"),
        ("Images could not be analyzed", "Images could not be analyzed"),
        ("Youtube: no posts in the last 365 days", "YouTube: no posts in the last 365 days"),
    ],
)
def test_stored_text_reads_properly(stored: str, shown: str) -> None:
    assert readable(stored) == shown


def test_day_reads_iso_text_and_datetimes() -> None:
    assert day("2025-10-07T14:03:00+00:00") == "7 Oct 2025"
    assert day(dt.datetime(2026, 11, 3, tzinfo=dt.UTC)) == "3 Nov 2026"
    assert day(None) == ""
    assert day("not a date") == "not a date"
    assert day(dt.date(2026, 11, 20)) == "20 Nov 2026"  # a follow-up day: a date, no zone


@pytest.mark.parametrize(
    ("value", "places", "shown"),
    [
        (0, 2, "₹0.00"),
        (12.5, 2, "₹12.50"),
        (5000, 0, "₹5,000"),
        (100000, 0, "₹1,00,000"),
        ("12345678.5", 2, "₹1,23,45,678.50"),
        (-950, 0, "-₹950"),
        (None, 2, "₹0.00"),
    ],
)
def test_rupees_use_indian_grouping(value: object, places: int, shown: str) -> None:
    assert inr(value, places) == shown  # pyright: ignore[reportArgumentType]


def test_times_show_in_india_time() -> None:
    shown = local(dt.datetime(2026, 11, 3, 17, 15, tzinfo=dt.UTC))
    assert shown is not None
    assert (shown.hour, shown.minute) == (22, 45)
    # 20:00 UTC is past midnight in India
    assert day(dt.datetime(2026, 11, 3, 20, 0, tzinfo=dt.UTC)) == "4 Nov 2026"


def test_place_tidies_erp_capitals() -> None:
    class Row:
        def __init__(self, city: str | None, region: str | None, country: str | None) -> None:
            self.city, self.region, self.country = city, region, country

    assert place(Row("LOS ANGELES", "CA", "US")) == "Los Angeles, CA"
    assert place(Row("LONDON", None, "GB")) == "London, GB"
    assert place(Row("McAllen", "TX", "US")) == "McAllen, TX"
    assert place(Row(None, None, "US")) == "US"


def test_trade_topics_get_a_gemstone_by_key_or_label_and_how_they_sell_gets_none() -> None:
    assert jewel("bridal") == jewel("Bridal") == "ruby"
    assert jewel("Lab-grown") == "emerald"
    for plain in ("wholesale", "Retail", "Trade terms", "", None, "Something else"):
        assert jewel(plain) == "", plain
    assert set(TRADE_TONES) <= set(TRADE_TOPICS)
    # Each product topic has its own colour, so two chips side by side never match.
    assert len(set(TRADE_TONES.values())) == len(TRADE_TONES)


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ("77 DIAMONDS LTD", "77 Diamonds Ltd"),
        ("9066 - 3808 QUEBEC INC. DBA SIGNATURE 801", "9066 - 3808 Quebec Inc. DBA Signature 801"),
        ("1-800-LOOSE DIAMONDS INC", "1-800-Loose Diamonds Inc"),
        ("MICHAEL'S JEWELERS", "Michael's Jewelers"),
        ("HOUSE OF GOLD AND SILVER", "House of Gold and Silver"),
        ("47 DDC", "47 DDC"),  # initials stay
        ("JCB GEMS LLC", "JCB Gems LLC"),
        ("1/EXIMCO", "1/Eximco"),
        ("Acme Jewels", "Acme Jewels"),  # typed in mixed case: left alone
        ("", ""),
        (None, ""),
    ],
)
def test_names_in_capitals_show_in_title_case(stored: str | None, shown: str) -> None:
    assert name_case(stored) == shown
