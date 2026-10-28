"""No-login fallback for YouTube, the one channel of Agent-Reach that needs no account.

Agent-Reach reads YouTube through yt-dlp but has no "latest videos of a channel" action, so this
adapter calls yt-dlp (a pip dependency, public-domain licence) the same way. It never signs in
and never uses browser cookies. It is opt-in: list "noauth_youtube" in SOURCES_YOUTUBE (or tick it
in Settings), because reading YouTube this way is outside YouTube's API terms; the official
YouTube Data API adapter stays the default.

Agent-Reach's Instagram, Facebook and X channels are not used: they work only with a logged-in
personal session copied from a browser.
"""

import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal, cast

from app.sources.base import CallRecord, Post, ProfileMeta, ProfileTarget, SourceError, parse_time

Extractor = Callable[[str, dict[str, Any]], dict[str, Any]]
Operation = Literal["profile", "posts"]


def _yt_dlp_extract(url: str, options: dict[str, Any]) -> dict[str, Any]:
    import yt_dlp  # imported on use: the app runs without it when the adapter is off

    with yt_dlp.YoutubeDL(cast(Any, options)) as ydl:
        info = ydl.extract_info(url, download=False)
    return cast(dict[str, Any], info or {})


def _entries(info: dict[str, Any]) -> list[dict[str, Any]]:
    raw: object = info.get("entries")
    if not isinstance(raw, list):
        return []
    return [cast(dict[str, Any], e) for e in cast(list[object], raw) if isinstance(e, dict)]


def _channel_videos_url(target: ProfileTarget) -> str:
    base = target.url.rstrip("/")
    return base if base.endswith("/videos") else f"{base}/videos"


def _posted(video: dict[str, Any]) -> Any:
    date = video.get("upload_date")  # YYYYMMDD
    if isinstance(date, str) and len(date) == 8:
        return parse_time(f"{date[:4]}-{date[4:6]}-{date[6:8]}")
    return parse_time(video.get("timestamp"))


class NoLoginYouTubeAdapter:
    name = "noauth_youtube:ytdlp:1"
    ready = True

    def __init__(self, *, timeout: float = 120.0, extractor: Extractor | None = None) -> None:
        self._timeout = timeout
        self._extract = extractor or _yt_dlp_extract

    def estimate_cost(self, operation: Operation, results: int) -> Decimal:
        return Decimal(0)

    def _options(self, **extra: Any) -> dict[str, Any]:
        return {
            "quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": False,
            "socket_timeout": self._timeout, "cookiefile": None, "ignoreerrors": True, **extra,
        }  # fmt: skip

    def _record(self, operation: Operation, started: float, results: int,
                kind: Any = None) -> CallRecord:  # fmt: skip
        latency = int((time.monotonic() - started) * 1000)
        status: Literal["ok", "error"] = "error" if kind else "ok"
        return CallRecord(self.name, operation, results, 1, Decimal(0), latency, status, kind)

    def _call(self, url: str, options: dict[str, Any], operation: Operation) -> dict[str, Any]:
        started = time.monotonic()
        try:
            info = self._extract(url, options)
        except Exception as exc:  # yt-dlp raises its own DownloadError family
            text = str(exc).lower()
            kind = "not_found" if ("does not exist" in text or "404" in text) else "unavailable"
            record = self._record(operation, started, 0, kind)
            raise SourceError(kind, f"{self.name}: {type(exc).__name__}", record) from exc
        if not info:
            record = self._record(operation, started, 0, "not_found")
            raise SourceError("not_found", f"{self.name}: channel not found", record)
        info["_started"] = started
        return info

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        options = self._options(extract_flat="in_playlist", playlistend=1)
        info = self._call(_channel_videos_url(target), options, "profile")
        meta = ProfileMeta(
            display_name=info.get("channel") or info.get("uploader") or info.get("title"),
            bio=info.get("description"),
            followers=info.get("channel_follower_count"),
            posts_count=info.get("playlist_count") or (len(_entries(info)) or None),
            account_type="business",
            raw={k: info.get(k) for k in ("id", "channel_id", "channel", "channel_url")},
        )
        return meta, self._record("profile", info["_started"], 1)

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        info = self._call(
            _channel_videos_url(target), self._options(playlistend=max(1, limit)), "posts"
        )
        posts = [self._post(video) for video in _entries(info)[:limit]]
        return posts, self._record("posts", info["_started"], len(posts))

    @staticmethod
    def _post(video: dict[str, Any]) -> Post:
        video_id = video.get("id")
        watch = f"https://www.youtube.com/watch?v={video_id}" if video_id else None
        words = [video.get("title"), video.get("description")]
        caption = " ".join(str(w) for w in words if w)[:2200] or None
        metrics = {
            key: int(value)
            for key in ("view_count", "like_count", "comment_count")
            if isinstance(value := video.get(key), int)
        }
        tags: object = video.get("tags")
        hashtags = (
            [t for t in cast(list[object], tags) if isinstance(t, str)]
            if isinstance(tags, list)
            else []
        )
        return Post(
            platform_post_id=video_id,
            permalink=video.get("webpage_url") or watch,
            posted_at=_posted(video),
            caption=caption,
            hashtags=hashtags[:30],
            metrics=metrics,
            media_type="video",
            thumbnail_url=video.get("thumbnail"),
            raw={k: video.get(k) for k in ("id", "title", "upload_date", "duration")},
        )
