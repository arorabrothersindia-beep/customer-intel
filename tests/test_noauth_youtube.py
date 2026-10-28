"""The no-login YouTube fallback (Agent-Reach's method, via yt-dlp): opt-in, never signs in."""

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest

from app.config import get_settings
from app.sources.base import ProfileTarget, SourceError
from app.sources.chain import build_chains, collect
from app.sources.noauth import NoLoginYouTubeAdapter

TARGET = ProfileTarget("youtube", "@acmejewels", "https://www.youtube.com/@acmejewels")
RECENT = (dt.date.today() - dt.timedelta(days=3)).strftime("%Y%m%d")
CHANNEL = {
    "channel": "Acme Jewels", "description": "Lab-grown diamond rings.",
    "channel_follower_count": 1200, "playlist_count": 40,
    "entries": [
        {"id": "v1", "title": "Bridal drop", "description": "New halo rings #bridal",
         "upload_date": RECENT, "view_count": 900, "like_count": 40, "tags": ["bridal", 7]},
        {"id": "v2", "title": "Studio tour", "upload_date": "20250102"},
        "not a dict",
    ],
}  # fmt: skip


class FakeYtDlp:
    def __init__(self, info: dict[str, Any] | None = None, error: str | None = None) -> None:
        self.info, self.error = info, error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, url: str, options: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((url, options))
        if self.error:
            raise RuntimeError(self.error)
        return dict(self.info or {})


def test_profile_and_posts_are_read_without_signing_in() -> None:
    fake = FakeYtDlp(CHANNEL)
    adapter = NoLoginYouTubeAdapter(extractor=fake)

    meta, call = adapter.profile(TARGET)
    posts, _ = adapter.posts(TARGET, 20)

    assert (meta.display_name, meta.followers, meta.posts_count) == ("Acme Jewels", 1200, 40)
    assert call.cost_inr == Decimal(0)
    assert [p.platform_post_id for p in posts] == ["v1", "v2"]
    assert posts[0].permalink == "https://www.youtube.com/watch?v=v1"
    assert posts[0].metrics == {"view_count": 900, "like_count": 40}
    assert posts[0].hashtags == ["bridal"]
    assert posts[0].posted_at is not None
    assert posts[0].complete
    url, options = fake.calls[-1]
    assert url == "https://www.youtube.com/@acmejewels/videos"
    assert options["cookiefile"] is None
    assert "cookiesfrombrowser" not in options
    assert options["playlistend"] == 20


def test_errors_become_source_errors_with_a_ledger_record() -> None:
    gone = NoLoginYouTubeAdapter(extractor=FakeYtDlp(error="ERROR: This channel does not exist."))
    with pytest.raises(SourceError) as missing:
        gone.profile(TARGET)
    assert missing.value.kind == "not_found"
    assert missing.value.record is not None
    assert missing.value.record.status == "error"

    flaky = NoLoginYouTubeAdapter(extractor=FakeYtDlp(error="HTTP Error 429: Too Many Requests"))
    with pytest.raises(SourceError) as limited:
        flaky.posts(TARGET, 5)
    assert limited.value.kind == "unavailable"


def test_off_unless_listed_and_then_it_backs_up_the_official_api() -> None:
    base = get_settings().model_copy(update={"youtube_api_key": None})
    assert build_chains(base)["youtube"] == []  # default: official API only, and no key set

    opted = base.model_copy(update={"sources_youtube": ["youtube_api", "noauth_youtube"]})
    chain = build_chains(opted)["youtube"]
    assert [a.name for a in chain] == ["noauth_youtube:ytdlp:1"]

    chain[0]._extract = FakeYtDlp(CHANNEL)  # pyright: ignore[reportAttributeAccessIssue]
    result = collect(chain, TARGET, limit=20, budget_inr=Decimal(5), inactive_after_days=365)
    assert result.activity == "active"
    assert result.adapter == "noauth_youtube:ytdlp:1"
    assert len(result.posts) == 2
