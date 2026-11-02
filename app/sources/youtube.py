"""YouTube Data API v3 adapter (official, free within the daily quota).

Calls: channels.list (1 unit), playlistItems.list (1 unit), videos.list (1 unit).
Legacy /c/ custom URLs have no exact lookup short of search.list (100 units). Most became
@handles of the same name in 2022, so /c/name is tried as @name (1 unit); only if that finds
nothing does it become a gap asking for the channel's @handle or /channel/ URL.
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

API = "https://www.googleapis.com/youtube/v3"
_HASHTAG = re.compile(r"#(\w{2,50})")


class YouTubeAdapter:
    name = "youtube_api:1"

    def __init__(self, api_key: str, *, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(timeout=20.0)
        self._headers = {"X-Goog-Api-Key": api_key, "Accept": "application/json"}
        self._channels: dict[str, dict[str, Any]] = {}

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal:
        return Decimal(0)

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        started = time.monotonic()
        try:
            channel = self._channel(target)
        except SourceError as exc:
            record = self._record("profile", 0, 1, started, exc.kind)
            raise SourceError(exc.kind, str(exc), record) from exc
        snippet = as_dict(channel.get("snippet"))
        stats = as_dict(channel.get("statistics"))
        meta = ProfileMeta(
            display_name=snippet.get("title"),
            bio=snippet.get("description"),
            followers=None
            if stats.get("hiddenSubscriberCount")
            else as_int(stats.get("subscriberCount")),
            posts_count=as_int(stats.get("videoCount")),
            location=snippet.get("country"),
            raw=channel,
        )
        return meta, self._record("profile", 1, 1, started)

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        started = time.monotonic()
        units = 0 if target.handle in self._channels else 1  # channels.list unless cached
        try:
            channel = self._channel(target)
            uploads = channel.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
            if not uploads:
                return [], self._record("posts", 0, units, started)
            items = self._get(
                "playlistItems",
                {"part": "contentDetails", "playlistId": uploads, "maxResults": min(limit, 50)},
            ).get("items", [])
            units += 1
            ids = [i["contentDetails"]["videoId"] for i in items if i.get("contentDetails")]
            if not ids:
                return [], self._record("posts", 0, units, started)
            videos = self._get("videos", {"part": "snippet,statistics", "id": ",".join(ids)})
            units += 1
        except SourceError as exc:
            record = self._record("posts", 0, max(units, 1), started, exc.kind)
            raise SourceError(exc.kind, str(exc), record) from exc
        posts = [self._post(v) for v in dicts(videos.get("items"))]
        posts.sort(key=lambda p: p.posted_at.timestamp() if p.posted_at else 0, reverse=True)
        return posts[:limit], self._record("posts", len(posts), units, started)

    def _channel(self, target: ProfileTarget) -> dict[str, Any]:
        if target.handle in self._channels:
            return self._channels[target.handle]
        handle = target.handle
        params: dict[str, Any] = {"part": "snippet,statistics,contentDetails"}
        if handle.startswith("@"):
            params["forHandle"] = handle
        elif handle.startswith("channel:"):
            params["id"] = handle.removeprefix("channel:")
        elif handle.startswith("user/"):
            params["forUsername"] = handle.removeprefix("user/")
        elif handle.startswith("c/") and handle.removeprefix("c/"):
            params["forHandle"] = "@" + handle.removeprefix("c/")  # usually the same name
        else:
            raise SourceError(
                "not_found", "Legacy custom URL; add the channel's @handle or /channel/ URL instead"
            )
        items = dicts(self._get("channels", params).get("items"))
        if not items and handle.startswith("c/"):
            raise SourceError(
                "not_found", "Legacy custom URL; add the channel's @handle or /channel/ URL instead"
            )
        if not items:
            raise SourceError("not_found", "YouTube channel not found")
        self._channels[target.handle] = items[0]
        return items[0]

    def _get(self, resource: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._client.get(f"{API}/{resource}", params=params, headers=self._headers)
        except httpx.HTTPError as exc:
            raise SourceError(
                "unavailable", f"YouTube API unreachable: {type(exc).__name__}"
            ) from exc
        if response.status_code == 200:
            data: dict[str, Any] = response.json()
            return data
        raise SourceError(_error_kind(response), f"YouTube API HTTP {response.status_code}")

    def _post(self, video: dict[str, Any]) -> Post:
        snippet = as_dict(video.get("snippet"))
        stats = as_dict(video.get("statistics"))
        title = snippet.get("title") or ""
        description = snippet.get("description") or ""
        tags = {t.lower() for t in _HASHTAG.findall(f"{title} {description}")}
        video_id = video.get("id")
        thumbs = as_dict(snippet.get("thumbnails"))
        thumb = as_dict(thumbs.get("medium") or thumbs.get("default")).get("url")
        metrics = {
            key: value
            for key, value in (
                ("views", as_int(stats.get("viewCount"))),
                ("likes", as_int(stats.get("likeCount"))),
                ("comments", as_int(stats.get("commentCount"))),
            )
            if value is not None
        }
        return Post(
            platform_post_id=video_id,
            permalink=f"https://www.youtube.com/watch?v={video_id}" if video_id else None,
            posted_at=parse_time(snippet.get("publishedAt")),
            caption=f"{title}\n\n{description}".strip(),
            hashtags=sorted(tags),
            metrics=metrics,
            media_type="video",
            thumbnail_url=thumb,
            raw=video,
        )

    def _record(
        self,
        operation: Literal["profile", "posts"],
        results: int,
        units: int,
        started: float,
        error: ErrorKind | None = None,
    ) -> CallRecord:
        return CallRecord(
            adapter=self.name,
            operation=operation,
            results=results,
            units=units,
            cost_inr=Decimal(0),
            latency_ms=int((time.monotonic() - started) * 1000),
            status="error" if error else "ok",
            error_kind=error,
        )


def _error_kind(response: httpx.Response) -> ErrorKind:
    reasons: set[str] = set()
    try:
        body: Any = response.json()
        for err in dicts(as_dict(as_dict(body).get("error")).get("errors")):
            reasons.add(str(err.get("reason", "")))
    except ValueError:
        pass
    if reasons & {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"}:
        return "quota"
    if response.status_code in (400, 401, 403) and reasons & {
        "keyInvalid",
        "keyExpired",
        "forbidden",
        "accessNotConfigured",
    }:
        return "auth"
    if response.status_code == 404:
        return "not_found"
    if response.status_code == 429:
        return "rate_limited"
    if response.status_code in (401, 403):
        return "auth"
    return "unavailable"
