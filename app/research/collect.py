"""Collect step (F6, FR-10, FR-22, SI-1, SI-2): public posts for accepted business profiles."""

import datetime as dt
import hashlib
import json
import logging
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.admin import settings as tenant_settings
from app.models import ProviderCall, SocialAccount, SocialPost
from app.research.pipeline import StepContext, StepResult
from app.social.urls import COLLECTABLE
from app.sources.base import Post, ProfileTarget
from app.sources.chain import CollectResult, collect

log = logging.getLogger(__name__)
EXCERPT_CHARS = 2000


def collect_step(ctx: StepContext) -> StepResult:
    customer, settings = ctx.customer, ctx.settings
    accounts = ctx.db.scalars(
        select(SocialAccount).where(
            SocialAccount.customer_id == customer.id,
            SocialAccount.status == "accepted",
            SocialAccount.platform.in_(COLLECTABLE),
            SocialAccount.account_type != "personal",
        )
    ).all()
    now = dt.datetime.now(dt.UTC)
    fresh_after = now - dt.timedelta(days=settings.social_cache_days)
    spent = Decimal(0)
    switches = tenant_settings.for_tenant(ctx.db, customer.tenant_id)
    cap = tenant_settings.customer_cap(ctx.db, customer.tenant_id, settings.per_customer_cap_inr)
    gaps: list[str] = []
    for account in accounts:
        if account.collected_at is not None and account.collected_at >= fresh_after:
            continue  # 30-day cache (FR-22); a manual refresh clears collected_at
        budget = cap - ctx.run.cost_inr - spent
        result = collect(
            [
                a
                for a in ctx.sources.get(account.platform, [])
                if tenant_settings.adapter_enabled(switches, account.platform, a.name)
            ],
            ProfileTarget(account.platform, account.handle, account.url),
            limit=settings.posts_per_profile,
            budget_inr=budget,
            inactive_after_days=settings.inactive_after_days,
        )
        _log_calls(ctx, account, result)
        spent += result.cost_inr
        _apply(ctx, account, result, now)
        if result.gap:
            gaps.append(result.gap)
    return StepResult(cost_inr=spent, gaps=gaps)


def _log_calls(ctx: StepContext, account: SocialAccount, result: CollectResult) -> None:
    for call in result.calls:
        ctx.db.add(
            ProviderCall(
                tenant_id=account.tenant_id,
                run_id=ctx.run.id,
                customer_id=account.customer_id,
                platform=account.platform,
                adapter=call.adapter,
                operation=call.operation,
                results=call.results,
                units=call.units,
                cost_inr=call.cost_inr,
                latency_ms=call.latency_ms,
                status=call.status,
                error_kind=call.error_kind,
            )
        )


def _apply(
    ctx: StepContext, account: SocialAccount, result: CollectResult, now: dt.datetime
) -> None:
    account.activity = result.activity
    if result.meta is not None:
        meta = result.meta
        account.profile_meta = {
            "display_name": meta.display_name,
            "bio": meta.bio,
            "external_url": meta.external_url,
            "posts_count": meta.posts_count,
            "category": meta.category,
            "location": meta.location,
            "dropped_items": result.dropped,
        }
        account.followers = meta.followers
        if meta.account_type != "unknown":
            account.account_type = meta.account_type
    if result.dropped:
        log.info("dropped %d incomplete items for account %s", result.dropped, account.id)
    if not result.posts and (
        result.activity == "failed" or (result.activity == "unavailable" and result.meta is None)
    ):
        return  # leave collected_at unset so the next run retries
    account.collected_at = now
    account.collected_by = result.adapter
    if result.posts:
        _store_posts(ctx, account, result.posts, result.adapter or "unknown", now)
        account.last_post_at = max(p.posted_at for p in result.posts if p.posted_at)
    elif result.meta is not None and result.meta.last_post_at is not None:
        account.last_post_at = result.meta.last_post_at


def _store_posts(
    ctx: StepContext, account: SocialAccount, posts: list[Post], provider: str, now: dt.datetime
) -> None:
    existing = {
        p.platform_post_id: p
        for p in ctx.db.scalars(select(SocialPost).where(SocialPost.account_id == account.id))
    }
    seen: set[str] = set()
    for post in posts:
        if not (post.platform_post_id and post.permalink and post.posted_at):
            continue  # already filtered by SI-2; kept for the type checker
        seen.add(post.platform_post_id)
        stored = existing.get(post.platform_post_id)
        if stored is not None:
            # The first capture stays immutable (claims cite it); only live counters move.
            stored.metrics = post.metrics
            stored.last_seen_at = now
            continue
        raw: dict[str, Any] = post.raw
        ctx.db.add(
            SocialPost(
                tenant_id=account.tenant_id,
                account_id=account.id,
                platform_post_id=post.platform_post_id[:200],
                permalink=post.permalink[:1000],
                posted_at=post.posted_at,
                caption_excerpt=(post.caption or "")[:EXCERPT_CHARS] or None,
                hashtags=post.hashtags[:50],
                metrics=post.metrics,
                media_type=(post.media_type or "")[:40] or None,
                thumbnail_url=(post.thumbnail_url or "")[:2000] or None,
                raw=raw,
                content_hash=hashlib.sha256(
                    json.dumps(raw, sort_keys=True, default=str).encode()
                ).hexdigest(),
                provider=provider[:60],
                fetched_at=now,
                last_seen_at=now,
            )
        )
    # FR-22: a stored post inside the refreshed window that no longer appears was deleted
    # or hidden; drop its excerpt and raw item, keep the bare record for audit.
    oldest = min(p.posted_at for p in posts if p.posted_at)
    for post_id, stored in existing.items():
        if post_id not in seen and stored.removed_at is None and stored.posted_at >= oldest:
            stored.removed_at = now
            stored.caption_excerpt = None
            stored.raw = None
