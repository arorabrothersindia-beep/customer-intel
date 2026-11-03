"""Per-platform adapter chains with fallback and the activity check (PRD collection strategy).

Order per platform comes from settings (sources_<platform>); adapters without credentials are
left out, so an unconfigured source is simply off. For each profile: fetch metadata only
(one result), stop if private, personal, empty or inactive, and only then pay for posts.
A retryable failure (unavailable, rate limited, quota, auth) moves to the next adapter; a
definite answer (not found, private) does not.
"""

import datetime as dt
import logging
import threading
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

import httpx

from app.config import Settings
from app.social.urls import platform_name
from app.sources.base import (
    RETRYABLE,
    Adapter,
    CallRecord,
    Post,
    ProfileMeta,
    ProfileTarget,
    SourceError,
)
from app.sources.noauth import NoLoginYouTubeAdapter
from app.sources.official import InstagramBusinessDiscoveryAdapter, PendingOfficialAdapter
from app.sources.provider import ProviderAdapter
from app.sources.scrapers import InstaloaderAdapter, PublicPageAdapter
from app.sources.throttle import PlatformGate
from app.sources.youtube import YouTubeAdapter

log = logging.getLogger(__name__)

Activity = Literal[
    "active",
    "inactive",
    "empty",
    "private",
    "personal",
    "not_found",
    "failed",
    "no_source",
    "unavailable",
]


def build_chains(
    settings: Settings, *, client: httpx.Client | None = None
) -> dict[str, list[Adapter]]:
    available: dict[str, Adapter] = {
        "instagram_official": PendingOfficialAdapter("instagram_official:0"),
        "facebook_official": PendingOfficialAdapter("facebook_official:0"),
    }
    ig_user = (settings.meta_ig_user_id or "").strip()
    if settings.meta_access_token is not None and ig_user.lower() not in ("", "off", "none"):
        available["instagram_official"] = InstagramBusinessDiscoveryAdapter(
            settings.meta_access_token.get_secret_value(),
            ig_user,
            client=client,
            posts_per_profile=settings.posts_per_profile,
        )
    # No-login YouTube fallback (Agent-Reach's method): only used where SOURCES_YOUTUBE lists it.
    available["noauth_youtube"] = NoLoginYouTubeAdapter(timeout=settings.source_timeout_seconds)
    if settings.youtube_api_key is not None:
        available["youtube_api"] = YouTubeAdapter(
            settings.youtube_api_key.get_secret_value(), client=client
        )
    for slot in ("provider_primary", "provider_fallback"):
        config = (
            settings.provider_primary if slot == "provider_primary" else settings.provider_fallback
        )
        if config is not None:
            available[slot] = ProviderAdapter(
                slot, config, client=client, timeout=settings.source_timeout_seconds
            )
    if settings.social_scrapers_enabled:
        gate = scraper_gate(settings)
        pages = client or httpx.Client(timeout=settings.source_timeout_seconds)
        available["scraper_instagram"] = InstaloaderAdapter(
            gate, timeout=settings.source_timeout_seconds
        )
        for platform in ("facebook", "x"):
            available[f"scraper_{platform}"] = PublicPageAdapter(
                platform, gate, client=pages, user_agent=settings.crawler_user_agent
            )
    orders = {
        "instagram": settings.sources_instagram,
        "facebook": settings.sources_facebook,
        "youtube": settings.sources_youtube,
        "x": settings.sources_x,
    }
    chains: dict[str, list[Adapter]] = {}
    for platform, order in orders.items():
        # An adapter that isn't ready (no approval or credentials yet) is the same as off: it
        # must not turn "not set up" into "all sources failed, try again later".
        chain = [
            available[name]
            for name in order
            if name in available and getattr(available[name], "ready", True)
        ]
        chains[platform] = [
            a for a in chain if not isinstance(a, ProviderAdapter) or a.supports(platform)
        ]
    return chains


_gates: dict[tuple[float, float, int, int], PlatformGate] = {}
_gates_lock = threading.Lock()


def scraper_gate(settings: Settings) -> PlatformGate:
    """One gate per worker process (per configuration), shared by every scraper adapter."""
    key = (
        settings.scraper_min_interval_seconds,
        settings.scraper_max_interval_seconds,
        settings.scraper_strikes_to_pause,
        settings.scraper_pause_minutes,
    )
    with _gates_lock:
        if key not in _gates:
            _gates[key] = PlatformGate(
                min_interval=key[0], max_interval=key[1], strikes_to_pause=key[2],
                pause_seconds=key[3] * 60,
            )  # fmt: skip
        return _gates[key]


@dataclass
class CollectResult:
    activity: Activity
    meta: ProfileMeta | None = None
    posts: list[Post] = field(default_factory=list[Post])
    dropped: int = 0  # SI-2: items without id, permalink or timestamp
    adapter: str | None = None
    calls: list[CallRecord] = field(default_factory=list[CallRecord])
    gap: str | None = None

    @property
    def cost_inr(self) -> Decimal:
        return sum((c.cost_inr for c in self.calls), Decimal(0))


def collect(
    chain: list[Adapter],
    target: ProfileTarget,
    *,
    limit: int,
    budget_inr: Decimal,
    inactive_after_days: int,
) -> CollectResult:
    label = platform_name(target.platform)
    if not chain:
        return CollectResult(
            "no_source", gap=f"{label}: no data source is set up yet, so posts were not collected"
        )
    result = CollectResult("failed")
    profile_from: Adapter | None = None
    for adapter in chain:
        if adapter.estimate_cost("profile", 1) > budget_inr - result.cost_inr:
            result.gap = f"{label}: per-customer cost cap reached"
            return result
        try:
            meta, record = adapter.profile(target)
        except SourceError as exc:
            _log_call(result, exc)
            if exc.kind in RETRYABLE:
                continue
            if exc.kind == "private":
                result.activity, result.gap = "private", f"{label}: profile is private"
            else:
                result.activity = "not_found"
                result.gap = f"{label}: profile not found (renamed or deleted?)"
            return result
        except Exception as exc:  # adapter bug or unexpected payload: treat as unavailable
            log.warning("adapter %s failed: %s", adapter.name, type(exc).__name__)
            continue
        result.calls.append(record)
        result.meta, profile_from = meta, adapter
        break
    if result.meta is None or profile_from is None:
        # Blocked, rate-limited or down: recorded as unavailable, retried on the next run.
        result.activity = "unavailable"
        result.gap = (
            result.gap or f"{label}: unavailable (all data sources failed); try again later"
        )
        return result

    meta = result.meta
    result.adapter = profile_from.name
    if meta.is_private:
        result.activity, result.gap = "private", f"{label}: profile is private"
        return result
    if meta.account_type == "personal":
        result.activity, result.gap = "personal", f"{label}: personal account skipped"
        return result
    if meta.posts_count == 0:
        result.activity, result.gap = "empty", f"{label}: profile has no posts"
        return result
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=inactive_after_days)
    if meta.last_post_at is not None and meta.last_post_at < cutoff:
        result.activity, result.gap = (
            "inactive",
            f"{label}: no posts in the last {inactive_after_days} days",
        )
        return result

    # Posts: start with the adapter that answered the profile, then the rest of the chain.
    ordered = [profile_from, *[a for a in chain if a is not profile_from]]
    for adapter in ordered:
        if adapter.estimate_cost("posts", limit) > budget_inr - result.cost_inr:
            result.gap = f"{label}: per-customer cost cap reached before fetching posts"
            return result
        try:
            posts, record = adapter.posts(target, limit)
        except SourceError as exc:
            _log_call(result, exc)
            if exc.kind in RETRYABLE:
                continue
            if exc.kind == "login_required":
                result.activity = "unavailable"
                result.gap = f"{label}: posts are shown only to signed-in users; profile only"
                return result
            break
        except Exception as exc:
            log.warning("adapter %s failed: %s", adapter.name, type(exc).__name__)
            continue
        result.calls.append(record)
        result.adapter = adapter.name
        complete = [p for p in posts if p.complete]
        result.dropped = len(posts) - len(complete)
        result.posts = complete
        newest = max((p.posted_at for p in complete if p.posted_at), default=None)
        if newest is not None and newest < cutoff:
            result.activity = "inactive"
            result.gap = f"{label}: no posts in the last {inactive_after_days} days"
        elif not complete:
            result.activity = "empty"
            result.gap = f"{label}: no usable posts returned"
        else:
            result.activity = "active"
        return result
    result.gap = f"{label}: posts could not be fetched; try again later"
    return result


def _log_call(result: CollectResult, exc: SourceError) -> None:
    if exc.record is not None:
        result.calls.append(exc.record)
