"""Instagram Business Discovery adapter (Meta Graph API), against a fake Graph API."""

from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from app.config import get_settings
from app.sources.base import ProfileTarget, SourceError
from app.sources.chain import build_chains, collect
from app.sources.official import InstagramBusinessDiscoveryAdapter
from tests.fakes import Recorder, client, json_response

TARGET = ProfileTarget("instagram", "adadiamonds", "https://www.instagram.com/adadiamonds/")
FOUND: dict[str, Any] = {
    "username": "adadiamonds",
    "name": "ADA Diamonds",
    "biography": "Lab-grown diamond fine jewelry",
    "website": "http://adadiamonds.com",
    "followers_count": 33563,
    "media_count": 5328,
    "media": {
        "data": [
            {"id": "m2", "caption": "New #bridal set", "timestamp": "2026-10-29T13:55:55+0000",
             "like_count": 120, "comments_count": 4, "permalink": "https://www.instagram.com/p/m2/",
             "media_type": "IMAGE"},
            {"id": "m1", "caption": "Studs", "timestamp": "2026-10-20T10:00:00+0000",
             "like_count": 80, "comments_count": 1, "permalink": "https://www.instagram.com/p/m1/",
             "media_type": "VIDEO"},
        ]
    },
}  # fmt: skip


def graph(found: dict[str, Any] | None = FOUND, error: tuple[int, dict[str, Any]] | None = None):
    def handle(request: httpx.Request) -> httpx.Response:
        if error:
            return json_response({"error": error[1]}, error[0])
        fields = parse_qs(urlsplit(str(request.url)).query)["fields"][0]
        assert fields.startswith("business_discovery.username(adadiamonds)")
        return json_response(
            {"business_discovery": found, "id": "1784"} if found else {"id": "1784"}
        )

    return handle


def test_profile_and_posts_come_from_one_call() -> None:
    recorder = Recorder()
    adapter = InstagramBusinessDiscoveryAdapter(
        "page-token", "1784", client=client(graph(), recorder)
    )

    meta, profile_call = adapter.profile(TARGET)
    posts, posts_call = adapter.posts(TARGET, limit=12)

    assert (meta.display_name, meta.followers, meta.posts_count) == ("ADA Diamonds", 33563, 5328)
    assert meta.external_url == "http://adadiamonds.com"
    assert meta.account_type == "business"
    assert meta.last_post_at is not None
    assert [p.platform_post_id for p in posts] == ["m2", "m1"]
    assert posts[0].hashtags == ["bridal"]
    assert posts[0].metrics == {"likes": 120, "comments": 4}
    assert posts[0].complete
    assert (profile_call.units, posts_call.units) == (1, 0)  # the posts came with the profile
    assert len(recorder.requests) == 1
    assert "page-token" not in str(recorder.requests[0].url)  # the token travels in a header
    assert recorder.requests[0].headers["Authorization"] == "Bearer page-token"


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        (400, {"code": 110, "message": "Invalid user id"}, "not_found"),
        (400, {"code": 4, "message": "Application request limit reached"}, "rate_limited"),
        (400, {"code": 190, "message": "Error validating access token"}, "auth"),
        (403, {"code": 10, "message": "Application does not have permission"}, "auth"),
        (500, {"message": "Unknown error"}, "unavailable"),
    ],
)
def test_graph_errors_are_mapped(status: int, error: dict[str, Any], kind: str) -> None:
    adapter = InstagramBusinessDiscoveryAdapter(
        "t", "1784", client=client(graph(error=(status, error)))
    )
    with pytest.raises(SourceError) as info:
        adapter.profile(TARGET)
    assert info.value.kind == kind
    assert info.value.record is not None


def test_an_account_that_is_not_business_is_not_found() -> None:
    adapter = InstagramBusinessDiscoveryAdapter("t", "1784", client=client(graph(found=None)))
    with pytest.raises(SourceError) as info:
        adapter.profile(TARGET)
    assert info.value.kind == "not_found"


def test_the_chain_uses_it_only_when_token_and_account_are_set() -> None:
    base = get_settings().model_copy(update={"provider_primary": None, "provider_fallback": None})
    assert build_chains(base)["instagram"] == []  # tests pin META_IG_USER_ID=off

    on = base.model_copy(update={"meta_access_token": SecretStr("t"), "meta_ig_user_id": "1784"})
    chain = build_chains(on, client=client(graph()))["instagram"]
    assert [a.name for a in chain] == ["instagram_official:1"]
    result = collect(chain, TARGET, limit=12, budget_inr=get_settings().per_customer_cap_inr,
                     inactive_after_days=365)  # fmt: skip
    assert result.activity == "active"
    assert len(result.posts) == 2
