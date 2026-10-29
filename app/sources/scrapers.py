"""Opt-in logged-out scrapers (SOCIAL_SCRAPERS_ENABLED, off by default).

Instagram, Facebook and X disallow crawlers in robots.txt and their terms; Finn chose to keep
these as an explicit opt-in (DECISIONS D57). They never sign in, never use cookies, browser
impersonation or other bot-detection workarounds, and go through PlatformGate: one request
per platform every 3-5 seconds, backoff on 429, and a cut-off after repeated blocks. When a
platform refuses logged-out access the profile is recorded as unavailable.

- Instagram: Instaloader (MIT) as a library, logged out, one connection attempt per call so it
  never sleeps on its own.
- Facebook and X: the public profile page's own metadata (og:title, og:description). Posts are
  behind a login on both, so none are collected.

Agent-Reach's X/Facebook channels and the Selenium "undetected" browsers in
social-media-profile-scrapers are not used: they need a logged-in session or evade bot
detection.
"""

import datetime as dt
import html
import itertools
import re
import threading
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal

import httpx

from app.sources.base import (
    CallRecord,
    ErrorKind,
    Post,
    ProfileMeta,
    ProfileTarget,
    SourceError,
)
from app.sources.throttle import (
    BlockedError,
    PlatformGate,
    PlatformPausedError,
    RateLimitedError,
)

Operation = Literal["profile", "posts"]


class _Scraper:
    name: str
    platform: str
    ready = True

    def __init__(self, gate: PlatformGate) -> None:
        self._gate = gate

    def estimate_cost(self, operation: Operation, results: int) -> Decimal:
        return Decimal(0)

    def _record(
        self, operation: Operation, started: float, results: int, kind: ErrorKind | None = None
    ) -> CallRecord:
        latency = int((time.monotonic() - started) * 1000)
        status: Literal["ok", "error"] = "error" if kind else "ok"
        return CallRecord(self.name, operation, results, 1, Decimal(0), latency, status, kind)

    def _polite[T](self, operation: Operation, request: Callable[[], T]) -> T:
        started = time.monotonic()
        try:
            return self._gate.call(self.platform, request)
        except PlatformPausedError as exc:
            message = f"{self.name}: paused after repeated blocks; unavailable for now"
            record = self._record(operation, started, 0, "unavailable")
            raise SourceError("unavailable", message, record) from exc
        except RateLimitedError as exc:
            record = self._record(operation, started, 0, "rate_limited")
            raise SourceError("rate_limited", f"{self.name}: rate-limited", record) from exc
        except BlockedError as exc:
            record = self._record(operation, started, 0, "unavailable")
            raise SourceError("unavailable", f"{self.name}: needs a login", record) from exc
        except SourceError as exc:
            raise SourceError(
                exc.kind, str(exc), self._record(operation, started, 0, exc.kind)
            ) from exc


# --- Instagram ------------------------------------------------------------------------------

ProfileFetch = Callable[[str], Any]  # username -> instaloader.Profile (or a test double)


def _instaloader_profile(timeout: float) -> ProfileFetch:
    def fetch(username: str) -> Any:
        import instaloader  # imported on use: only needed when the scraper is switched on

        loader = instaloader.Instaloader(
            quiet=True, download_pictures=False, download_videos=False,
            download_video_thumbnails=False, download_geotags=False, download_comments=False,
            save_metadata=False, compress_json=False, max_connection_attempts=1,
            request_timeout=timeout,
        )  # fmt: skip
        return instaloader.Profile.from_username(loader.context, username)

    return fetch


def _instaloader_error(exc: BaseException) -> Exception:
    """Map Instaloader's exceptions (and their causes) to gate or source errors."""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and len(chain) < 5:
        chain.append(current)
        current = current.__cause__
    names = {type(e).__name__ for e in chain}
    text = " ".join(str(e) for e in chain).lower()
    if "TooManyRequestsException" in names or "429" in text:
        return RateLimitedError(text[:200])
    if names & {"ProfileNotExistsException", "QueryReturnedNotFoundException"}:
        return SourceError("not_found", "instagram: profile not found")
    if "PrivateProfileNotFollowedException" in names:
        return SourceError("private", "instagram: profile is private")
    if names & {"LoginRequiredException", "QueryReturnedForbiddenException"} or any(
        word in text for word in ("401", "403", "login", "checkpoint")
    ):
        return BlockedError(text[:200])
    return SourceError("unavailable", f"instagram: {type(exc).__name__}")


class InstaloaderAdapter(_Scraper):
    name = "scraper_instagram:instaloader:1"
    platform = "instagram"

    def __init__(
        self, gate: PlatformGate, *, timeout: float = 30.0, fetch: ProfileFetch | None = None
    ) -> None:
        super().__init__(gate)
        self._fetch = fetch or _instaloader_profile(timeout)
        # profile() then posts() for the same handle reuse one fetch. Per thread: the adapter
        # is shared by the worker threads, and a stale copy must never reach another run.
        self._local = threading.local()

    def _profile(self, handle: str) -> Any:
        def request() -> Any:
            try:
                return self._fetch(handle)
            except Exception as exc:
                raise _instaloader_error(exc) from exc

        return request

    def _load(self, operation: Operation, handle: str) -> Any:
        """The profile; posts() right after profile() reuses it instead of asking again."""
        last: tuple[str, Any] | None = getattr(self._local, "last", None)
        if last is not None and last[0] == handle:
            return last[1]
        profile = self._polite(operation, self._profile(handle))
        self._local.last = (handle, profile)
        return profile

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        started = time.monotonic()
        self._local.last = None  # a fresh profile() always asks
        profile = self._load("profile", target.handle)
        meta = ProfileMeta(
            display_name=profile.full_name or None,
            bio=profile.biography or None,
            external_url=profile.external_url,
            followers=profile.followers,
            posts_count=profile.mediacount,
            is_private=bool(profile.is_private),
            account_type="business" if profile.is_business_account else "unknown",
            category=profile.business_category_name,
            raw={"username": profile.username, "userid": profile.userid},
        )
        return meta, self._record("profile", started, 1)

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        started = time.monotonic()
        profile = self._load("posts", target.handle)

        def first_posts() -> list[Any]:
            try:
                return list(itertools.islice(profile.get_posts(), max(1, limit)))
            except Exception as exc:
                raise _instaloader_error(exc) from exc

        items = self._polite("posts", first_posts)
        posts = [self._post(item) for item in items]
        return posts, self._record("posts", started, len(posts))

    @staticmethod
    def _post(item: Any) -> Post:
        posted: dt.datetime | None = item.date_utc
        if posted is not None and posted.tzinfo is None:
            posted = posted.replace(tzinfo=dt.UTC)
        caption: str | None = item.caption
        return Post(
            platform_post_id=item.shortcode,
            permalink=f"https://www.instagram.com/p/{item.shortcode}/",
            posted_at=posted,
            caption=caption[:2200] if caption else None,
            hashtags=list(item.caption_hashtags or [])[:30],
            metrics={"likes": int(item.likes or 0), "comments": int(item.comments or 0)},
            media_type="video" if item.is_video else "image",
            thumbnail_url=item.url,
            raw={"shortcode": item.shortcode, "typename": item.typename},
        )


# --- Facebook and X: public page metadata only -------------------------------------------------

_META = re.compile(
    r"<meta[^>]+(?:property|name)=[\"'](og:title|og:description)[\"'][^>]+content=[\"']([^\"']*)",
    re.I,
)
_LOGIN_WALL = ("log in", "log into", "sign up", "login", "you must log in", "join facebook")


class PublicPageAdapter(_Scraper):
    """A profile's public page, logged out: the name and description it shows to anyone."""

    def __init__(
        self,
        platform: Literal["facebook", "x"],
        gate: PlatformGate,
        *,
        client: httpx.Client,
        user_agent: str,
    ) -> None:
        super().__init__(gate)
        self.platform = platform
        self.name = f"scraper_{platform}:public:1"
        self._client = client
        self._user_agent = user_agent

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        started = time.monotonic()

        def request() -> dict[str, str]:
            try:
                response = self._client.get(
                    target.url, headers={"User-Agent": self._user_agent}, follow_redirects=True
                )
            except httpx.HTTPError as exc:
                raise SourceError("unavailable", f"{self.name}: {type(exc).__name__}") from exc
            if response.status_code == 429:
                raise RateLimitedError(f"{self.name}: 429")
            if response.status_code in (404, 410):
                raise SourceError("not_found", f"{self.name}: profile not found")
            if response.status_code in (401, 403) or "/login" in str(response.url):
                raise BlockedError(f"{self.name}: {response.status_code}")
            if response.status_code >= 400:
                raise SourceError("unavailable", f"{self.name}: HTTP {response.status_code}")
            found = {k.lower(): html.unescape(v).strip() for k, v in _META.findall(response.text)}
            title = found.get("og:title", "")
            if not title or any(word in title.lower() for word in _LOGIN_WALL):
                raise BlockedError(f"{self.name}: login wall")
            return found

        found = self._polite("profile", request)
        meta = ProfileMeta(
            display_name=found.get("og:title") or None,
            bio=found.get("og:description") or None,
            raw={"source": "public page metadata"},
        )
        return meta, self._record("profile", started, 1)

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        started = time.monotonic()
        record = self._record("posts", started, 0, "login_required")
        raise SourceError("login_required", f"{self.name}: posts need a login", record)
