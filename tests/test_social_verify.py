"""A YouTube channel linked only by its id is confirmed from the channel itself (free API)."""

from decimal import Decimal
from typing import Any, Literal

from app.social.verify import confirm_profile
from app.sources.base import CallRecord, ProfileMeta, ProfileTarget, SourceError

TARGET = ProfileTarget("youtube", "channel:UCoeQWS59ZmYIy", "https://www.youtube.com/channel/UCoe")
NAMES = ("a d diamonds inc", "A&D DIAMONDS INC", None)
SITE = "https://www.adadiamonds.com/"


def _call() -> CallRecord:
    return CallRecord("youtube_api:1", "profile", 1, 1, Decimal(0), 5, "ok")


class FakeYouTube:
    name = "youtube_api:1"

    def __init__(self, title: str, bio: str = "", handle: str = "", error: str | None = None):
        self.meta = ProfileMeta(display_name=title, bio=bio, raw={"snippet": {"customUrl": handle}})
        self.error = error

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal:
        return Decimal(0)

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        if self.error:
            raise SourceError("not_found", self.error, _call())
        return self.meta, _call()

    def posts(self, target: ProfileTarget, limit: int) -> Any:
        raise AssertionError("only the profile is needed")


def _confirm(adapter: FakeYouTube) -> Any:
    return confirm_profile([adapter], TARGET, score=0.75, names=NAMES, site=SITE)  # pyright: ignore[reportArgumentType]


def test_a_channel_named_like_the_company_is_accepted() -> None:
    result = _confirm(FakeYouTube("ADA Diamonds", handle="@adadiamonds"))
    assert result.accepted
    assert result.signals["title_similarity"] == 1.0
    assert result.calls[0].units == 1


def test_a_channel_that_links_back_to_the_website_is_accepted() -> None:
    result = _confirm(FakeYouTube("Diamond videos", bio="Shop at www.adadiamonds.com"))
    assert result.accepted
    assert result.signals["links_back"] is True


def test_an_unrelated_channel_stays_in_review() -> None:
    result = _confirm(FakeYouTube("Elan's videos", bio="My weekend vlog"))
    assert not result.accepted
    assert result.score == 0.75
    assert result.signals["profile_title"] == "Elan's videos"


def test_a_failed_lookup_changes_nothing_but_is_logged() -> None:
    result = _confirm(FakeYouTube("", error="gone"))
    assert not result.accepted
    assert result.signals == {"profile_check": "not_found"}
    assert len(result.calls) == 1


def test_without_a_free_official_adapter_nothing_is_looked_up() -> None:
    assert confirm_profile([], TARGET, score=0.75, names=NAMES, site=SITE) is None
