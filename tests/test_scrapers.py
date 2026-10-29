"""Opt-in logged-out scrapers: politeness (3-5 s spacing, 429 backoff, per-platform cut-off),
Instaloader mapping, public-page metadata, and "unavailable" instead of errors."""

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.config import get_settings
from app.sources.base import ProfileTarget, SourceError
from app.sources.chain import build_chains, collect
from app.sources.scrapers import InstaloaderAdapter, PublicPageAdapter
from app.sources.throttle import BlockedError, PlatformGate, PlatformPausedError, RateLimitedError


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 2))
        self.now += seconds


def _four_seconds(low: float, high: float) -> float:
    return 4.0


def _gate(clock: FakeTime, **overrides: Any) -> PlatformGate:
    options: dict[str, Any] = {
        "clock": clock.clock, "sleep": clock.sleep, "jitter": _four_seconds,
        "backoff_base": 30.0, "max_retries": 2, "strikes_to_pause": 3, "pause_seconds": 3600.0,
    }  # fmt: skip
    return PlatformGate(**(options | overrides))


def test_requests_to_one_platform_are_spaced_3_to_5_seconds() -> None:
    clock = FakeTime()
    gate = _gate(clock)
    gate.call("instagram", lambda: "a")
    clock.now += 1.0
    gate.call("instagram", lambda: "b")
    gate.call("x", lambda: "c")  # another platform has its own spacing

    assert clock.slept == [3.0]
    jitter = PlatformGate().__dict__["_jitter"]
    assert all(3.0 <= jitter(3.0, 5.0) <= 5.0 for _ in range(50))


def test_429_backs_off_exponentially_then_cuts_the_platform_off() -> None:
    clock = FakeTime()
    gate = _gate(clock)
    calls: list[str] = []

    def throttled() -> str:
        calls.append("hit")
        raise RateLimitedError("429")

    with pytest.raises(RateLimitedError):
        gate.call("instagram", throttled)  # 3 attempts: 2 strikes, then the third pauses
    assert len(calls) == 3
    assert [s for s in clock.slept if s >= 30] == [30.0, 60.0]  # exponential backoff
    assert gate.paused("instagram")

    with pytest.raises(PlatformPausedError):
        gate.call("instagram", throttled)
    assert len(calls) == 3  # paused: no request made
    assert gate.call("facebook", lambda: "ok") == "ok"  # other platforms carry on

    clock.now += 3600
    assert gate.call("instagram", lambda: "back") == "back"


def test_blocks_count_toward_the_cut_off_and_success_resets_it() -> None:
    clock = FakeTime()
    gate = _gate(clock)

    def blocked() -> str:
        raise BlockedError("login wall")

    for _ in range(2):
        with pytest.raises(BlockedError):
            gate.call("x", blocked)
    gate.call("x", lambda: "ok")  # resets the count
    for _ in range(2):
        with pytest.raises(BlockedError):
            gate.call("x", blocked)
    assert not gate.paused("x")
    with pytest.raises(BlockedError):
        gate.call("x", blocked)
    assert gate.paused("x")


# --- Instagram via Instaloader -----------------------------------------------------------------


class TooManyRequestsException(Exception):
    pass


class ConnectionException(Exception):
    pass


class LoginRequiredException(Exception):
    pass


class PrivateProfileNotFollowedException(Exception):
    pass


def _post(code: str, days_ago: int) -> SimpleNamespace:
    return SimpleNamespace(
        shortcode=code, date_utc=dt.datetime.now() - dt.timedelta(days=days_ago),
        caption=f"New lab-grown solitaires #{code}", caption_hashtags=[code], likes=12,
        comments=3, is_video=False, url=f"https://cdn.test/{code}.jpg", typename="GraphImage",
    )  # fmt: skip


def _profile(posts: list[SimpleNamespace]) -> SimpleNamespace:
    return SimpleNamespace(
        full_name="Brightstone Gems", biography="Fine jewelry since 1985",
        external_url="https://brightstonegems.com", followers=1200, mediacount=len(posts),
        is_private=False, is_business_account=True, business_category_name="Jewelry",
        username="brightstonegems", userid=1, get_posts=lambda: iter(posts),
    )  # fmt: skip


TARGET = ProfileTarget("instagram", "brightstonegems", "https://www.instagram.com/brightstonegems/")


def test_instaloader_profile_and_posts() -> None:
    clock = FakeTime()
    fetched: list[str] = []

    def fetch(username: str) -> SimpleNamespace:
        fetched.append(username)
        return _profile([_post("a1", 2), _post("b2", 9)])

    adapter = InstaloaderAdapter(_gate(clock), fetch=fetch)
    meta, record = adapter.profile(TARGET)
    posts, posts_record = adapter.posts(TARGET, 5)

    assert (meta.display_name, meta.followers, meta.account_type) == (
        "Brightstone Gems", 1200, "business",
    )  # fmt: skip
    assert [p.permalink for p in posts] == [
        "https://www.instagram.com/p/a1/", "https://www.instagram.com/p/b2/",
    ]  # fmt: skip
    assert all(p.complete and p.posted_at and p.posted_at.tzinfo for p in posts)
    assert fetched == ["brightstonegems"]  # posts reused the profile just fetched
    assert (record.cost_inr, posts_record.results) == (Decimal(0), 2)


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (LoginRequiredException("login required"), "unavailable"),
        (PrivateProfileNotFollowedException("private"), "private"),
        (ConnectionException("JSON Query: 404 Not Found"), "unavailable"),
    ],
)
def test_instaloader_errors_become_source_errors(error: Exception, kind: str) -> None:
    def fetch(_username: str) -> SimpleNamespace:
        raise error

    with pytest.raises(SourceError) as caught:
        InstaloaderAdapter(_gate(FakeTime()), fetch=fetch).profile(TARGET)
    assert caught.value.kind == kind
    assert caught.value.record is not None  # the failed call is still logged


def test_429_simulation_marks_instagram_unavailable_and_stops_asking() -> None:
    """Instaloader with one connection attempt surfaces a 429 as ConnectionException caused by
    TooManyRequestsException. After repeated 429s the platform is cut off for the run."""
    clock = FakeTime()
    asked: list[str] = []

    def fetch(username: str) -> SimpleNamespace:
        asked.append(username)
        try:
            raise TooManyRequestsException("429 Too Many Requests")
        except TooManyRequestsException as exc:
            raise ConnectionException("JSON Query to graphql/query: 429") from exc

    chain: list[Any] = [InstaloaderAdapter(_gate(clock), fetch=fetch)]
    first = collect(chain, TARGET, limit=5, budget_inr=Decimal(15), inactive_after_days=365)
    second = collect(chain, TARGET, limit=5, budget_inr=Decimal(15), inactive_after_days=365)

    assert first.activity == "unavailable"
    assert first.gap == "Instagram: unavailable (all data sources failed); try again later"
    assert [c.error_kind for c in first.calls] == ["rate_limited"]
    assert len(asked) == 3  # first try + 2 backoff retries, then the platform is paused
    assert [s for s in clock.slept if s >= 30] == [30.0, 60.0]
    assert second.activity == "unavailable"
    assert len(asked) == 3  # paused: nothing sent to Instagram
    assert [c.error_kind for c in second.calls] == ["unavailable"]


# --- Facebook and X public pages ------------------------------------------------------------------


def _pages(status: int, body: str, url: str = "https://x.com/brightstone") -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=body, request=httpx.Request("GET", url))

    return httpx.Client(transport=httpx.MockTransport(handler))


OG = """<html><head><meta property="og:title" content="Brightstone Gems (@brightstone)">
<meta property="og:description" content="Lab-grown diamond studio in NYC &amp; online"></head>"""
X_TARGET = ProfileTarget("x", "brightstone", "https://x.com/brightstone")


def test_public_page_metadata_then_posts_need_a_login() -> None:
    adapter = PublicPageAdapter("x", _gate(FakeTime()), client=_pages(200, OG), user_agent="ua")
    result = collect([adapter], X_TARGET, limit=5, budget_inr=Decimal(15), inactive_after_days=365)

    assert result.meta is not None
    assert result.meta.display_name == "Brightstone Gems (@brightstone)"
    assert result.meta.bio == "Lab-grown diamond studio in NYC & online"
    assert result.activity == "unavailable"
    assert result.gap == "X: posts are shown only to signed-in users; profile only"
    assert result.posts == []


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (200, '<meta property="og:title" content="Log into Facebook">', "unavailable"),
        (429, "", "rate_limited"),
        (404, "", "not_found"),
    ],
)
def test_public_page_failures(status: int, body: str, kind: str) -> None:
    adapter = PublicPageAdapter(
        "facebook", _gate(FakeTime(), max_retries=0), client=_pages(status, body), user_agent="ua"
    )
    with pytest.raises(SourceError) as caught:
        adapter.profile(ProfileTarget("facebook", "bg", "https://www.facebook.com/bg"))
    assert caught.value.kind == kind


def test_scrapers_are_off_unless_switched_on() -> None:
    settings = get_settings()
    off = build_chains(settings)
    assert not any(a.name.startswith("scraper_") for chain in off.values() for a in chain)
    assert off["x"] == []

    on = build_chains(settings.model_copy(update={"social_scrapers_enabled": True}))
    assert [a.name for a in on["instagram"]][:1] == ["scraper_instagram:instaloader:1"]
    assert [a.name for a in on["x"]] == ["scraper_x:public:1"]
    assert "scraper_facebook:public:1" in [a.name for a in on["facebook"]]


def test_a_reused_profile_never_crosses_threads() -> None:
    import threading

    fetched: list[str] = []

    def fetch(username: str) -> SimpleNamespace:
        fetched.append(username)
        return _profile([_post("a1", 2)])

    adapter = InstaloaderAdapter(_gate(FakeTime(), min_interval=0, max_interval=0), fetch=fetch)
    adapter.profile(TARGET)  # this thread now holds the profile

    def other_thread() -> None:
        adapter.posts(TARGET, 3)  # must fetch its own copy

    worker = threading.Thread(target=other_thread)
    worker.start()
    worker.join()
    adapter.posts(TARGET, 3)  # this thread reuses its own
    assert fetched == ["brightstonegems", "brightstonegems"]
