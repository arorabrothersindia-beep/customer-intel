"""Monthly refresh of accepted social profiles (FR-22, automatic).

Once a day the worker looks for customers whose research finished more than
`social_cache_days` ago and who have an accepted business profile on a platform this server
can collect from. Their runs continue after the social step: new posts are collected (the
collect step's own cache lets anything fresher be), then analysis and the briefing. Unchanged
posts reuse the earlier analysis and pitch, so a quiet profile costs nothing. The usual
spending limits apply to every refresh, as to any run.
"""

import datetime as dt
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Customer, ImportBatch, ResearchRun, SocialAccount
from app.ops.health import ai_down
from app.research.queue import rerun_after_social
from app.social.urls import COLLECTABLE
from app.sources.base import Adapter

log = logging.getLogger(__name__)
REFRESH_ACTION = "research.auto_refresh"


def refresh_due_profiles(
    db: Session,
    settings: Settings,
    sources: dict[str, list[Adapter]],
    *,
    now: dt.datetime | None = None,
) -> int:
    """Queue the customers that are due; returns how many were queued."""
    if not settings.social_auto_refresh:
        return 0
    platforms = [p for p in COLLECTABLE if sources.get(p)]  # Facebook on hold: no adapter
    if not platforms:
        return 0
    cutoff = (now or dt.datetime.now(dt.UTC)) - dt.timedelta(days=settings.social_cache_days)
    candidates = db.scalars(
        select(Customer)
        .join(ImportBatch, ImportBatch.id == Customer.batch_id)
        .where(
            Customer.status != "merged",
            Customer.suppressed.is_(False),
            ImportBatch.research_status.in_(("done", "idle", "running")),
            Customer.id.in_(
                select(SocialAccount.customer_id).where(
                    SocialAccount.status == "accepted",
                    SocialAccount.account_type != "personal",
                    SocialAccount.platform.in_(platforms),
                )
            ),
        )
        .order_by(Customer.priority_score.desc().nulls_last())  # best prospects first
    ).all()
    queued = 0
    down: dict[uuid.UUID, bool] = {}  # by account: new posts wait until the AI can read them
    for customer in candidates:
        if queued >= settings.social_refresh_per_day:
            break  # the rest follow tomorrow: spreads the cost and the platform calls
        run = db.scalar(
            select(ResearchRun)
            .where(ResearchRun.customer_id == customer.id)
            .order_by(ResearchRun.created_at.desc())
            .limit(1)
        )
        # Only a finished run that is old enough: one researched or refreshed in the last
        # month waits, and one still working (or waiting for review) is left alone.
        if run is None or run.status not in ("done", "partial"):
            continue
        if run.finished_at is None or run.finished_at >= cutoff:
            continue
        if customer.tenant_id not in down:
            down[customer.tenant_id] = ai_down(db, customer.tenant_id)
        if down[customer.tenant_id]:
            continue
        if rerun_after_social(db, customer=customer, action=REFRESH_ACTION, user_id=None, ip=None):
            queued += 1
    if queued:
        log.info("monthly profile refresh: %d customers queued", queued)
    return queued
