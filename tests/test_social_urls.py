# ruff: noqa: E501  # URL test table reads best one case per line
import pytest

from app.social.urls import parse_profile


@pytest.mark.parametrize(
    ("url", "platform", "handle", "canonical"),
    [
        ("https://www.instagram.com/AcmeJewels/", "instagram", "acmejewels", "https://www.instagram.com/acmejewels/"),
        ("http://instagram.com/acme.jewels?igsh=xyz", "instagram", "acme.jewels", "https://www.instagram.com/acme.jewels/"),
        ("https://m.facebook.com/AcmeJewelsNYC", "facebook", "acmejewelsnyc", "https://www.facebook.com/acmejewelsnyc"),
        ("https://www.facebook.com/profile.php?id=100064123456789", "facebook", "id:100064123456789", "https://www.facebook.com/profile.php?id=100064123456789"),
        ("https://facebook.com/pages/Acme-Jewels/123456789", "facebook", "id:123456789", "https://www.facebook.com/123456789"),
        ("https://www.facebook.com/plugins/page.php?href=https%3A%2F%2Fwww.facebook.com%2Facmejewels&tabs=timeline", "facebook", "acmejewels", "https://www.facebook.com/acmejewels"),
        ("https://www.youtube.com/@AcmeJewels", "youtube", "@acmejewels", "https://www.youtube.com/@acmejewels"),
        ("https://youtube.com/channel/UC1234567890abcdefghijAB", "youtube", "channel:UC1234567890abcdefghijAB", "https://www.youtube.com/channel/UC1234567890abcdefghijAB"),
        ("https://www.youtube.com/c/AcmeJewels/videos", "youtube", "c/acmejewels", "https://www.youtube.com/c/acmejewels"),
        ("https://in.linkedin.com/company/acme-jewels", "linkedin", "company/acme-jewels", "https://www.linkedin.com/company/acme-jewels/"),
        ("https://twitter.com/AcmeJewels", "x", "acmejewels", "https://x.com/acmejewels"),
        ("https://www.tiktok.com/@acmejewels?lang=en", "tiktok", "@acmejewels", "https://www.tiktok.com/@acmejewels"),
    ],
)  # fmt: skip
def test_profiles_recognized(url: str, platform: str, handle: str, canonical: str) -> None:
    ref = parse_profile(url)

    assert ref is not None
    assert (ref.platform, ref.handle, ref.url) == (platform, handle, canonical)
    assert not ref.personal


@pytest.mark.parametrize(
    "url",
    [
        "https://www.instagram.com/p/Cx1abc/",
        "https://www.instagram.com/reel/Cx1abc/",
        "https://www.instagram.com/explore/tags/diamonds/",
        "https://www.facebook.com/sharer/sharer.php?u=https://acme.test",
        "https://www.facebook.com/dialog/share?app_id=1",
        "https://www.facebook.com/events/123/",
        "https://www.facebook.com/groups/jewellers/",
        "https://www.facebook.com/facebook",
        "https://www.youtube.com/watch?v=abc123",
        "https://www.youtube.com/embed/abc123",
        "https://youtu.be/abc123",
        "https://twitter.com/intent/tweet?text=hi",
        "https://twitter.com/share?url=x",
        "https://www.linkedin.com/shareArticle?mini=true",
        "https://www.instagram.com/",
        "https://acme.test/instagram",
        "mailto:hello@acme.test",
        "javascript:void(0)",
    ],
)
def test_non_profile_urls_ignored(url: str) -> None:
    assert parse_profile(url) is None


def test_linkedin_personal_profile_flagged() -> None:
    ref = parse_profile("https://www.linkedin.com/in/jane-doe-123/")

    assert ref is not None
    assert ref.personal
    assert ref.handle == "in/jane-doe-123"
