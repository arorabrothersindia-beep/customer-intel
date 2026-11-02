import json
from decimal import Decimal

import httpx
import pytest

from app.config import ProviderConfig
from app.sources.base import ProfileTarget, SourceError
from app.sources.provider import ProviderAdapter
from app.sources.youtube import YouTubeAdapter
from tests.fakes import (
    IG_PROFILE,
    Recorder,
    client,
    ig_post,
    json_response,
    provider_api,
    provider_config_json,
    youtube_api,
    youtube_video,
)

YT = ProfileTarget("youtube", "@acmejewels", "https://www.youtube.com/@acmejewels")
IG = ProfileTarget("instagram", "acmejewels", "https://www.instagram.com/acmejewels/")
VIDEOS = [
    youtube_video("v3", "2026-10-10T10:00:00Z", "Bridal sets"),
    youtube_video("v1", "2026-08-01T10:00:00Z", "Old video"),
    youtube_video("v2", "2026-09-05T10:00:00Z", "Ring sizing guide"),
]


def test_youtube_profile_and_posts() -> None:
    recorder = Recorder()
    adapter = YouTubeAdapter("yt-secret-key", client=client(youtube_api(VIDEOS), recorder))

    meta, profile_call = adapter.profile(YT)
    posts, posts_call = adapter.posts(YT, limit=2)

    assert (meta.display_name, meta.followers, meta.posts_count) == ("Acme Jewels", 1200, 3)
    assert [p.platform_post_id for p in posts] == ["v3", "v2"]  # newest first, limited
    assert posts[0].permalink == "https://www.youtube.com/watch?v=v3"
    assert posts[0].hashtags == ["bridal", "diamonds"]
    assert posts[0].metrics == {"views": 100, "likes": 7, "comments": 2}
    assert posts[0].complete
    assert (profile_call.units, posts_call.units) == (1, 2)  # channel cached for posts
    assert profile_call.cost_inr == posts_call.cost_inr == Decimal(0)
    # The key travels in a header, never in a URL.
    assert all("yt-secret-key" not in str(r.url) for r in recorder.requests)
    assert recorder.requests[0].headers["X-Goog-Api-Key"] == "yt-secret-key"
    assert "forHandle=%40acmejewels" in str(recorder.requests[0].url)


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (403, {"error": {"errors": [{"reason": "quotaExceeded"}]}}, "quota"),
        (400, {"error": {"errors": [{"reason": "keyInvalid"}]}}, "auth"),
        (500, {}, "unavailable"),
        (429, {}, "rate_limited"),
    ],
)
def test_youtube_errors_mapped(status: int, body: dict[str, object], kind: str) -> None:
    adapter = YouTubeAdapter("k", client=client(lambda r: json_response(body, status)))

    with pytest.raises(SourceError) as info:
        adapter.profile(YT)

    assert info.value.kind == kind
    assert info.value.record is not None
    assert info.value.record.status == "error"


def test_youtube_missing_channel_and_legacy_url() -> None:
    adapter = YouTubeAdapter("k", client=client(youtube_api([], channel=None)))

    with pytest.raises(SourceError) as missing:
        adapter.profile(YT)
    with pytest.raises(SourceError) as legacy:
        adapter.profile(ProfileTarget("youtube", "c/acme", "https://www.youtube.com/c/acme"))

    assert missing.value.kind == legacy.value.kind == "not_found"
    assert "@handle" in str(legacy.value)


def test_a_legacy_custom_url_is_tried_as_a_handle_of_the_same_name() -> None:
    recorder = Recorder()
    adapter = YouTubeAdapter("k", client=client(youtube_api(VIDEOS), recorder))

    meta, call = adapter.profile(
        ProfileTarget("youtube", "c/acmejewels", "https://www.youtube.com/c/acmejewels")
    )

    assert meta.display_name == "Acme Jewels"
    assert call.units == 1  # one channels.list, not a 100-unit search
    assert "forHandle=%40acmejewels" in str(recorder.requests[0].url)


def _provider(routes: dict[str, object], recorder: Recorder | None = None) -> ProviderAdapter:
    config = ProviderConfig.model_validate_json(
        provider_config_json(
            {"instagram_profile": "cheap~ig-profile", "instagram_posts": "cheap~ig-posts"}
        )
    )
    return ProviderAdapter(
        "provider_primary",
        config,
        client=client(provider_api(routes), recorder),
        timeout=30,  # pyright: ignore[reportArgumentType]
    )


def test_provider_profile_mapping_and_request_shape() -> None:
    recorder = Recorder()
    adapter = _provider({"cheap~ig-profile": [IG_PROFILE]}, recorder)

    meta, call = adapter.profile(IG)

    assert meta.account_type == "business"
    assert meta.followers == 5400
    assert meta.external_url == "https://acme-jewels.test/"
    assert meta.category == "Jewelry/Watches"
    assert meta.last_post_at is not None
    assert call.results == 1
    assert call.cost_inr == Decimal("0.004")  # Rs 4 per 1,000 results
    request = recorder.requests[0]
    assert str(request.url).startswith(
        "https://api.apify.com/v2/acts/cheap~ig-profile/run-sync-get-dataset-items"
    )
    assert request.headers["Authorization"] == "Bearer test-token-abc"
    assert "test-token-abc" not in str(request.url)
    assert json.loads(request.content) == {"usernames": ["acmejewels"]}


def test_provider_posts_mapping_limit_and_nested_shape() -> None:
    items = [
        ig_post("A1", "2026-10-02T09:00:00.000Z", "New #bridal line"),
        ig_post("A2", "2026-09-30T09:00:00.000Z", "Workshop day"),
        ig_post("A3", "2026-09-01T09:00:00.000Z", "Old"),
    ]
    recorder = Recorder()
    adapter = _provider({"cheap~ig-posts": items}, recorder)

    posts, call = adapter.posts(IG, limit=2)

    assert json.loads(recorder.requests[0].content) == {
        "username": ["acmejewels"],
        "resultsLimit": 2,
    }
    assert [p.platform_post_id for p in posts] == ["id-A1", "id-A2"]
    assert posts[0].permalink == "https://www.instagram.com/p/A1/"
    assert posts[0].hashtags == ["bridal", "diamonds"]
    assert posts[0].metrics == {"likes": 40, "comments": 3}
    assert call.results == 3  # billed for what the provider returned

    nested = _provider({"cheap~ig-posts": [{**IG_PROFILE, "latestPosts": items[:1]}]})
    posts, _ = nested.posts(IG, limit=5)
    assert [p.platform_post_id for p in posts] == ["id-A1"]


@pytest.mark.parametrize(
    ("items", "kind"),
    [
        ([{"error": "not_found", "errorDescription": "Profile does not exist"}], "not_found"),
        ([{"error": "restricted", "errorDescription": "This account is private"}], "private"),
    ],
)
def test_provider_in_band_errors(items: list[dict[str, str]], kind: str) -> None:
    with pytest.raises(SourceError) as info:
        _provider({"cheap~ig-profile": items}).profile(IG)
    assert info.value.kind == kind


@pytest.mark.parametrize(("status", "kind"), [(402, "quota"), (401, "auth"), (502, "unavailable")])
def test_provider_http_errors(status: int, kind: str) -> None:
    def failing(body: dict[str, object]) -> httpx.Response:
        return json_response({}, status)

    adapter = _provider({"cheap~ig-profile": failing})

    with pytest.raises(SourceError) as info:
        adapter.profile(IG)

    assert info.value.kind == kind
    assert info.value.record is not None


def test_personal_instagram_detected() -> None:
    personal = {
        **IG_PROFILE,
        "isBusinessAccount": False,
        "isProfessionalAccount": False,
        "businessCategoryName": None,
    }
    meta, _ = _provider({"cheap~ig-profile": [personal]}).profile(IG)

    assert meta.account_type == "personal"
