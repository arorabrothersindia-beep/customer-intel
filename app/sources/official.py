"""Official Meta adapters.

Instagram: the Graph API's Business Discovery, called as LGD's own Instagram business account
(META_IG_USER_ID) with a Page token (META_ACCESS_TOKEN). It returns a business or creator
account's public profile and recent posts by username, in one call; personal accounts are not
available (they are never analyzed anyway). Free; Meta limits calls per hour.

Facebook: Page data for other businesses needs Meta business verification and app review, so
its adapter stays switched off until then.
"""

import re
import time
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
    as_dict,
    as_int,
    dicts,
    parse_time,
)

GRAPH = "https://graph.facebook.com"
_HASHTAG = re.compile(r"#(\w{2,50})")
_PROFILE_FIELDS = "username,name,biography,website,followers_count,media_count"
_MEDIA_FIELDS = "id,caption,timestamp,like_count,comments_count,permalink,media_type,thumbnail_url"
RATE_LIMIT_CODES = {4, 17, 32, 613, 80002}


class PendingOfficialAdapter:
    ready = False  # left out of the chains until Meta approves the app (no credentials yet)

    def __init__(self, name: str) -> None:
        self.name = name

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal:
        return Decimal(0)

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        raise SourceError("unavailable", f"{self.name} is not approved yet")

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        raise SourceError("unavailable", f"{self.name} is not approved yet")


class InstagramBusinessDiscoveryAdapter:
    name = "instagram_official:1"
    ready = True

    def __init__(
        self,
        access_token: str,
        ig_user_id: str,
        *,
        client: httpx.Client | None = None,
        posts_per_profile: int = 12,
    ) -> None:
        self._client = client or httpx.Client(timeout=20.0)
        self._headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        self._ig_user_id = ig_user_id
        self._limit = posts_per_profile
        self._found: dict[str, dict[str, Any]] = {}  # handle -> last discovery answer

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal:
        return Decimal(0)

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        started = time.monotonic()
        try:
            found = self._discover(target.handle, self._limit)
        except SourceError as exc:
            record = _record(self.name, "profile", 0, started, exc.kind)
            raise SourceError(exc.kind, str(exc), record) from exc
        media = dicts(as_dict(found.get("media")).get("data"))
        meta = ProfileMeta(
            display_name=found.get("name") or found.get("username"),
            bio=found.get("biography"),
            external_url=found.get("website"),
            followers=as_int(found.get("followers_count")),
            posts_count=as_int(found.get("media_count")),
            account_type="business",  # Business Discovery only returns business/creator accounts
            last_post_at=max(
                (t for m in media if (t := parse_time(m.get("timestamp"))) is not None),
                default=None,
            ),
            raw=found,
        )
        return meta, _record(self.name, "profile", 1, started)

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        started = time.monotonic()
        cached = self._found.get(target.handle.lower())
        units = 0  # the profile call already returned the posts
        try:
            if cached is None or limit > self._limit:
                cached = self._discover(target.handle, limit)
                units = 1
        except SourceError as exc:
            record = _record(self.name, "posts", 0, started, exc.kind, units=1)
            raise SourceError(exc.kind, str(exc), record) from exc
        media = dicts(as_dict(cached.get("media")).get("data"))
        posts = [_post(m) for m in media][:limit]
        return posts, _record(self.name, "posts", len(posts), started, units=units)

    def _discover(self, handle: str, limit: int) -> dict[str, Any]:
        username = handle.lstrip("@").split("/")[0]
        fields = (
            f"business_discovery.username({username})"
            f"{{{_PROFILE_FIELDS},media.limit({min(limit, 50)}){{{_MEDIA_FIELDS}}}}}"
        )
        try:
            response = self._client.get(
                f"{GRAPH}/{self._ig_user_id}", params={"fields": fields}, headers=self._headers
            )
        except httpx.HTTPError as exc:
            raise SourceError(
                "unavailable", f"Instagram API unreachable: {type(exc).__name__}"
            ) from exc
        body: Any = response.json() if response.content else {}
        if response.status_code != 200:
            kind, message = _error(response.status_code, as_dict(body).get("error"))
            raise SourceError(kind, message)
        found = as_dict(as_dict(body).get("business_discovery"))
        if not found:
            raise SourceError("not_found", "Not a business or creator account on Instagram")
        self._found[handle.lower()] = found
        return found


def _post(media: dict[str, Any]) -> Post:
    caption = media.get("caption") or ""
    metrics = {
        key: value
        for key, value in (
            ("likes", as_int(media.get("like_count"))),
            ("comments", as_int(media.get("comments_count"))),
        )
        if value is not None
    }
    return Post(
        platform_post_id=media.get("id"),
        permalink=media.get("permalink"),
        posted_at=parse_time(media.get("timestamp")),
        caption=caption,
        hashtags=sorted({t.lower() for t in _HASHTAG.findall(caption)}),
        metrics=metrics,
        media_type=str(media.get("media_type") or "").lower() or None,
        thumbnail_url=media.get("thumbnail_url"),
        raw=media,
    )


def _error(status: int, error: Any) -> tuple[ErrorKind, str]:
    err = as_dict(error)
    code = as_int(err.get("code"))
    message = str(err.get("message") or f"HTTP {status}")[:200]
    if code in RATE_LIMIT_CODES or status == 429:
        return "rate_limited", f"Instagram API rate limit: {message}"
    if code == 190 or status == 401:
        return "auth", f"Instagram token rejected: {message}"
    if code == 10 or code == 200:
        return "auth", f"Instagram permission missing: {message}"
    if code == 110 or "cannot find user" in message.lower() or status == 404:
        return "not_found", "No business or creator account with that username"
    if status == 400:
        return "not_found", f"Instagram account not available: {message}"
    return "unavailable", f"Instagram API HTTP {status}: {message}"


def _record(
    adapter: str,
    operation: Literal["profile", "posts"],
    results: int,
    started: float,
    error: ErrorKind | None = None,
    *,
    units: int = 1,
) -> CallRecord:
    return CallRecord(
        adapter=adapter, operation=operation, results=results, units=units,
        cost_inr=Decimal(0), latency_ms=int((time.monotonic() - started) * 1000),
        status="error" if error else "ok", error_kind=error,
    )  # fmt: skip
