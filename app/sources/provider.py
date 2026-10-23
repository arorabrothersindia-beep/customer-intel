"""Pay-per-result scraping provider adapter (Apify-style "run actor, get dataset items").

The PRD's bake-off decides which actors to use, so actors and their inputs are configuration
(ProviderConfig), and output mapping tolerates the field names common across Instagram and
Facebook scrapers. The candidate keys below are a best guess from provider documentation:
VERIFY them against real output during the bake-off (DECISIONS D22) and extend the lists.

The token travels in the Authorization header, never in the URL, so it cannot leak into logs.
Inputs receive only {handle}, {url} and {limit}.
"""

import re
import time
from decimal import Decimal
from typing import Any, Literal

import httpx

from app.config import ActorConfig, ProviderConfig
from app.sources.base import (
    AccountType,
    CallRecord,
    ErrorKind,
    Post,
    ProfileMeta,
    ProfileTarget,
    SourceError,
    as_int,
    as_list,
    dicts,
    parse_time,
)

# Candidate keys per normalized field, most specific first.
PROFILE_KEYS: dict[str, tuple[str, ...]] = {
    "display_name": ("fullName", "full_name", "title", "name", "pageName"),
    "bio": ("biography", "bio", "intro", "about", "description"),
    "external_url": ("externalUrl", "external_url", "website", "websites"),
    "followers": ("followersCount", "followers_count", "followers", "likes"),
    "posts_count": ("postsCount", "posts_count", "mediaCount"),
    "private": ("private", "isPrivate", "is_private"),
    "business": ("isBusinessAccount", "is_business_account"),
    "professional": ("isProfessionalAccount", "is_professional_account"),
    "category": ("businessCategoryName", "category_name", "category", "categories"),
    "location": ("address", "location", "city"),
    "latest": ("latestPosts", "posts", "latest_posts"),
}
POST_KEYS: dict[str, tuple[str, ...]] = {
    "id": ("id", "postId", "post_id", "shortCode", "shortcode", "code"),
    "permalink": ("url", "postUrl", "post_url", "permalink", "link", "topLevelUrl"),
    "posted_at": ("timestamp", "time", "date", "taken_at", "publishedAt", "created_time"),
    "caption": ("caption", "text", "message", "description", "postText"),
    "hashtags": ("hashtags",),
    "likes": ("likesCount", "likes", "reactionsCount", "likes_count"),
    "comments": ("commentsCount", "comments", "comments_count"),
    "shares": ("sharesCount", "shares", "shares_count"),
    "views": ("videoViewCount", "videoPlayCount", "views", "viewsCount"),
    "media_type": ("type", "media_type", "productType"),
    "thumbnail": ("displayUrl", "thumbnailUrl", "thumbnail", "image", "imageUrl"),
}
_HASHTAG = re.compile(r"#(\w{2,50})")
_PLACEHOLDER = re.compile(r"\{(handle|url|limit)\}")


def first(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = item.get(key)
        if value not in (None, "", []):
            return value
    return None


class ProviderAdapter:
    def __init__(
        self,
        slot: str,
        config: ProviderConfig,
        *,
        client: httpx.Client | None = None,
        timeout: float,
    ) -> None:
        self.name = f"{slot}:{config.kind}:1"
        self._config = config
        self._client = client or httpx.Client(timeout=timeout)
        self._timeout = timeout

    def supports(self, platform: str) -> bool:
        return (
            f"{platform}_profile" in self._config.actors
            and f"{platform}_posts" in self._config.actors
        )

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal:
        return self._config.inr_per_1000_results * results / 1000

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        items, record = self._run(target, "profile", limit=1)
        if not items:
            raise SourceError("not_found", "Provider returned no profile", record)
        return self._profile(items[0]), record

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        items, record = self._run(target, "posts", limit=limit)
        # Some actors nest posts inside a profile item.
        nested = dicts(first(items[0], PROFILE_KEYS["latest"])) if len(items) == 1 else []
        if nested:
            items = nested
        posts = [self._post(item, target) for item in items]
        posts.sort(key=lambda p: p.posted_at.timestamp() if p.posted_at else 0, reverse=True)
        return posts[:limit], record

    def _run(
        self, target: ProfileTarget, operation: Literal["profile", "posts"], *, limit: int
    ) -> tuple[list[dict[str, Any]], CallRecord]:
        actor = self._config.actors.get(f"{target.platform}_{operation}")
        if actor is None:
            raise SourceError("unavailable", f"No {target.platform} {operation} actor configured")
        started = time.monotonic()
        url = f"{self._config.base_url}/v2/acts/{actor.id}/run-sync-get-dataset-items"
        try:
            response = self._client.post(
                url,
                json=_render(actor, target, limit),
                params={"timeout": int(self._timeout)},
                headers={"Authorization": f"Bearer {self._config.token.get_secret_value()}"},
                timeout=self._timeout + 10,
            )
        except httpx.HTTPError as exc:
            record = self._record(operation, 0, started, "unavailable")
            raise SourceError(
                "unavailable", f"Provider unreachable: {type(exc).__name__}", record
            ) from exc
        if response.status_code not in (200, 201):
            kind = _error_kind(response.status_code)
            raise SourceError(
                kind,
                f"Provider HTTP {response.status_code}",
                self._record(operation, 0, started, kind),
            )
        try:
            data: Any = response.json()
        except ValueError as exc:
            record = self._record(operation, 0, started, "unavailable")
            raise SourceError("unavailable", "Provider returned invalid JSON", record) from exc
        items = dicts(data)
        # Actors signal missing/private profiles in-band.
        if items and all("error" in i or "errorDescription" in i for i in items):
            text = " ".join(f"{i.get('error', '')} {i.get('errorDescription', '')}" for i in items)
            text = text.lower()
            kind: ErrorKind = "private" if "private" in text else "not_found"
            raise SourceError(
                kind,
                "Provider could not read the profile",
                self._record(operation, 0, started, kind),
            )
        return items, self._record(operation, len(items), started)

    def _profile(self, item: dict[str, Any]) -> ProfileMeta:
        external: Any = first(item, PROFILE_KEYS["external_url"])
        if isinstance(external, list):
            external = next((e for e in as_list(external) if isinstance(e, str)), None)
        category: Any = first(item, PROFILE_KEYS["category"])
        if isinstance(category, list):
            category = ", ".join(str(c) for c in as_list(category))
        latest_times = [
            t
            for p in dicts(first(item, PROFILE_KEYS["latest"]))
            if (t := parse_time(first(p, POST_KEYS["posted_at"]))) is not None
        ]
        location: Any = first(item, PROFILE_KEYS["location"])
        return ProfileMeta(
            display_name=_str(first(item, PROFILE_KEYS["display_name"])),
            bio=_str(first(item, PROFILE_KEYS["bio"])),
            external_url=_str(external),
            followers=as_int(first(item, PROFILE_KEYS["followers"])),
            posts_count=as_int(first(item, PROFILE_KEYS["posts_count"])),
            is_private=first(item, PROFILE_KEYS["private"]) is True,
            account_type=_account_type(item, category),
            category=_str(category),
            location=_str(location) if not isinstance(location, dict) else None,
            last_post_at=max(latest_times, default=None),
            raw=item,
        )

    def _post(self, item: dict[str, Any], target: ProfileTarget) -> Post:
        caption = _str(first(item, POST_KEYS["caption"]))
        tags: Any = first(item, POST_KEYS["hashtags"])
        if isinstance(tags, list):
            hashtags = [str(t).lstrip("#").lower() for t in as_list(tags)]
        else:
            hashtags = [t.lower() for t in _HASHTAG.findall(caption or "")]
        metrics = {
            name: value
            for name in ("likes", "comments", "shares", "views")
            if (value := as_int(first(item, POST_KEYS[name]))) is not None
        }
        post_id = first(item, POST_KEYS["id"])
        return Post(
            platform_post_id=str(post_id) if post_id is not None else None,
            permalink=_str(first(item, POST_KEYS["permalink"])),
            posted_at=parse_time(first(item, POST_KEYS["posted_at"])),
            caption=caption,
            hashtags=sorted(set(hashtags)),
            metrics=metrics,
            media_type=_str(first(item, POST_KEYS["media_type"])),
            thumbnail_url=_str(first(item, POST_KEYS["thumbnail"])),
            raw=item,
        )

    def _record(
        self,
        operation: Literal["profile", "posts"],
        results: int,
        started: float,
        error: ErrorKind | None = None,
    ) -> CallRecord:
        return CallRecord(
            adapter=self.name,
            operation=operation,
            results=results,
            units=results,
            cost_inr=self.estimate_cost(operation, results),
            latency_ms=int((time.monotonic() - started) * 1000),
            status="error" if error else "ok",
            error_kind=error,
        )


def _render(actor: ActorConfig, target: ProfileTarget, limit: int) -> Any:
    values = {"handle": target.handle.removeprefix("@"), "url": target.url, "limit": str(limit)}

    def fill(value: Any) -> Any:
        if isinstance(value, str):
            if value == "{limit}":
                return limit
            return _PLACEHOLDER.sub(lambda m: values[m.group(1)], value)
        if isinstance(value, list):
            return [fill(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]
        return value

    return fill(actor.input)


def _account_type(item: dict[str, Any], category: Any) -> AccountType:
    business = first(item, PROFILE_KEYS["business"])
    professional = first(item, PROFILE_KEYS["professional"])
    if business is True:
        return "business"
    if professional is True:
        return "creator"
    if category:
        return "business"  # pages with a category (Facebook pages) are business pages
    if business is False and professional is False:
        return "personal"
    return "unknown"


def _str(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _error_kind(status: int) -> ErrorKind:
    if status in (401, 403):
        return "auth"
    if status == 402:
        return "quota"  # out of credits
    if status == 404:
        return "not_found"
    if status == 429:
        return "rate_limited"
    return "unavailable"
