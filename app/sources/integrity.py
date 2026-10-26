"""Source integrity checks run by the worker (PRD SI-4, SI-5).

SI-4 second-source audit: about `integrity_audit_ratio` of collected accounts (picked by a
stable hash of the account id, so about that share of posts) are re-fetched through a
different adapter in the platform's chain. Stored posts are compared with the second copy on
caption text, post date and engagement counts; mismatches raise an alert.

SI-5 permalink spot-check: a random sample of stored posts is fetched at its public URL.
404/410 means the post is gone: it is marked removed exactly as when a refresh misses it.
Anything else that is not a 2xx (login walls, robots.txt, rate limits) is inconclusive.
"""

import datetime as dt
import hashlib
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.admin import settings as tenant_settings
from app.config import Settings
from app.crawl.fetcher import FetchError, PageFetcher
from app.models import (
    Customer,
    IntegrityCheck,
    IntegrityOutcome,
    ProviderCall,
    SocialAccount,
    SocialPost,
)
from app.sources.base import Adapter, CallRecord, Post, ProfileTarget, SourceError

log = logging.getLogger(__name__)

DATE_TOLERANCE = dt.timedelta(hours=24)  # providers round or shift time zones
COUNT_TOLERANCE = 0.5  # engagement moves between fetches; flag only large gaps
COUNT_MIN_GAP = 20


@dataclass(frozen=True, slots=True)
class PassSummary:
    checked: int
    outcomes: dict[str, int]


def selected_for_audit(account_id: uuid.UUID, ratio: float) -> bool:
    bucket = int.from_bytes(hashlib.sha256(account_id.bytes).digest()[:4], "big") % 10_000
    return bucket < ratio * 10_000


def _norm(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()


def compare_posts(stored: list[SocialPost], fetched: list[Post]) -> dict[str, int]:
    """Count differences between our capture and a second source's copy."""
    by_id = {p.platform_post_id: p for p in fetched if p.platform_post_id}
    span_start = min((p.posted_at for p in fetched if p.posted_at), default=None)
    diff = {"compared": 0, "text": 0, "dates": 0, "counts": 0, "missing": 0}
    for post in stored:
        other = by_id.get(post.platform_post_id)
        if other is None:
            if span_start is not None and post.posted_at >= span_start:
                diff["missing"] += 1  # inside the second source's window but absent there
            continue
        diff["compared"] += 1
        ours = post.caption_excerpt or ""
        if _norm(ours) != _norm((other.caption or "")[: len(ours)]):  # ours may be cut
            diff["text"] += 1
        if other.posted_at is None or abs(other.posted_at - post.posted_at) > DATE_TOLERANCE:
            diff["dates"] += 1
        for metric, ours in post.metrics.items():
            theirs = other.metrics.get(metric)
            if isinstance(ours, int) and theirs is not None:
                gap = abs(ours - theirs)
                if gap > COUNT_MIN_GAP and gap > COUNT_TOLERANCE * max(ours, theirs):
                    diff["counts"] += 1
                    break
    return diff


def _log_call(db: Session, account: SocialAccount, record: CallRecord) -> None:
    db.add(
        ProviderCall(
            tenant_id=account.tenant_id,
            customer_id=account.customer_id,
            platform=account.platform,
            adapter=record.adapter,
            operation=record.operation,
            results=record.results,
            units=record.units,
            cost_inr=record.cost_inr,
            latency_ms=record.latency_ms,
            status=record.status,
            error_kind=record.error_kind,
        )
    )


def _record(
    db: Session,
    account: SocialAccount,
    second: str | None,
    outcome: IntegrityOutcome,
    details: dict[str, Any],
    now: dt.datetime,
) -> None:
    db.add(
        IntegrityCheck(
            tenant_id=account.tenant_id,
            kind="second_source",
            account_id=account.id,
            primary_adapter=account.collected_by,
            second_adapter=second,
            checked_at=now,
            outcome=outcome,
            details=details,
        )
    )


def audit_second_source(
    db: Session, settings: Settings, sources: dict[str, list[Adapter]]
) -> PassSummary:
    """One SI-4 pass over recently collected accounts. `db` is a system session."""
    now = dt.datetime.now(dt.UTC)
    already = exists().where(
        IntegrityCheck.account_id == SocialAccount.id,
        IntegrityCheck.kind == "second_source",
        IntegrityCheck.checked_at >= SocialAccount.collected_at,
    )
    candidates = db.scalars(
        select(SocialAccount)
        .join(Customer, Customer.id == SocialAccount.customer_id)
        .where(
            SocialAccount.collected_at >= now - dt.timedelta(days=settings.integrity_window_days),
            SocialAccount.collected_by.is_not(None),
            Customer.suppressed.is_(False),
            ~already,
        )
        .order_by(SocialAccount.collected_at)
        .execution_options(all_tenants=True)
    ).all()
    picked = [a for a in candidates if selected_for_audit(a.id, settings.integrity_audit_ratio)]
    outcomes: dict[str, int] = {}
    for account in picked[: settings.integrity_accounts_per_pass]:
        outcome = _audit_account(db, settings, sources, account, now)
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        db.commit()
    return PassSummary(sum(outcomes.values()), outcomes)


def _audit_account(
    db: Session,
    settings: Settings,
    sources: dict[str, list[Adapter]],
    account: SocialAccount,
    now: dt.datetime,
) -> IntegrityOutcome:
    switches = tenant_settings.for_tenant(db, account.tenant_id)
    alternates = [
        a
        for a in sources.get(account.platform, [])
        if a.name != account.collected_by
        and tenant_settings.adapter_enabled(switches, account.platform, a.name)
    ]
    if not alternates:
        _record(db, account, None, "skipped", {"reason": "no_second_source"}, now)
        return "skipped"
    stored = list(
        db.scalars(
            select(SocialPost).where(
                SocialPost.account_id == account.id, SocialPost.removed_at.is_(None)
            )
        )
    )
    second = alternates[0]
    try:
        fetched, record = second.posts(
            ProfileTarget(account.platform, account.handle, account.url),
            settings.posts_per_profile,
        )
    except SourceError as exc:
        if exc.record is not None:
            _log_call(db, account, exc.record)
        _record(db, account, second.name, "error", {"error_kind": exc.kind}, now)
        return "error"
    except Exception as exc:  # adapter bug or odd payload
        log.warning("integrity audit via %s failed: %s", second.name, type(exc).__name__)
        _record(db, account, second.name, "error", {"error_kind": type(exc).__name__}, now)
        return "error"
    _log_call(db, account, record)
    diff = compare_posts(stored, [p for p in fetched if p.complete])
    if not stored or not fetched:
        outcome: IntegrityOutcome = "inconclusive"
    elif (
        diff["compared"] == 0 or diff["text"] or diff["dates"] or diff["counts"] or diff["missing"]
    ):
        outcome = "mismatch"
    else:
        outcome = "match"
    _record(db, account, second.name, outcome, diff, now)
    if outcome == "mismatch":
        log.warning("SI-4 mismatch for account %s via %s: %s", account.id, second.name, diff)
    return outcome


def spot_check_permalinks(db: Session, settings: Settings, fetcher: PageFetcher) -> PassSummary:
    """One SI-5 pass over a random sample of live posts. `db` is a system session."""
    now = dt.datetime.now(dt.UTC)
    recent = exists().where(
        IntegrityCheck.post_id == SocialPost.id,
        IntegrityCheck.kind == "permalink",
        IntegrityCheck.checked_at >= now - dt.timedelta(days=settings.integrity_window_days),
    )
    posts = db.scalars(
        select(SocialPost)
        .where(SocialPost.removed_at.is_(None), ~recent)
        .order_by(func.random())
        .limit(settings.integrity_permalinks_per_pass)
        .execution_options(all_tenants=True)
    ).all()
    outcomes: dict[str, int] = {}
    for post in posts:
        details: dict[str, Any] = {}
        try:
            result = fetcher.fetch(post.permalink)
        except FetchError as exc:
            outcome: IntegrityOutcome = "inconclusive"
            details["reason"] = exc.reason[:60]  # never the URL or page text
        else:
            details["status"] = result.status
            if result.status in (404, 410):
                outcome = "gone"
                post.removed_at, post.caption_excerpt, post.raw = now, None, None
            elif 200 <= result.status < 300:
                outcome = "match"
            else:
                outcome = "inconclusive"
        db.add(
            IntegrityCheck(
                tenant_id=post.tenant_id,
                kind="permalink",
                post_id=post.id,
                primary_adapter=post.provider,
                checked_at=now,
                outcome=outcome,
                details=details,
            )
        )
        db.commit()
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
    return PassSummary(sum(outcomes.values()), outcomes)
