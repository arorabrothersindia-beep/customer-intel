"""Small display helpers: platform names as the platforms write them, plurals in text stored
before it was pluralised properly, and dates in words."""

import datetime as dt

import pytest

from app.social.urls import platform_name
from app.web.deps import day, readable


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
