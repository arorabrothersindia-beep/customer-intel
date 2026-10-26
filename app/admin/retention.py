"""Daily retention job (FR-24, NFR data retention).

Per tenant (admin-configurable): reports 12 months, cached posts 90 days, raw website text
30 days. Posts and pages past their period lose their text and raw payload but keep the
link, date and hash, so evidence records stay explainable; reports and their claims past
their period are deleted. Also prunes login attempts and expired sessions, and flags
deletion requests past their 30-day deadline.
"""

import datetime as dt
import logging
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update

from app import audit
from app.admin import settings as tenant_settings
from app.admin.deletion import overdue
from app.db.session import system_session
from app.models import (
    Claim,
    LoginAttempt,
    Report,
    ResearchRun,
    SocialAccount,
    SocialPost,
    Source,
    Tenant,
    UserSession,
)

log = logging.getLogger(__name__)


def _rows(result: Any) -> int:
    return cast(CursorResult[Any], result).rowcount


def run_retention(now: dt.datetime | None = None) -> dict[str, dict[str, int]]:
    now = now or dt.datetime.now(dt.UTC)
    results: dict[str, dict[str, int]] = {}
    with system_session() as db:
        for tenant in db.scalars(select(Tenant)):
            keep = tenant_settings.load(tenant).retention
            post_cutoff = now - dt.timedelta(days=keep.post_days)
            page_cutoff = now - dt.timedelta(days=keep.page_text_days)
            report_cutoff = now - dt.timedelta(days=keep.report_days)
            accounts = select(SocialAccount.id).where(SocialAccount.tenant_id == tenant.id)
            counts = {
                "posts_stripped": _rows(
                    db.execute(
                        update(SocialPost)
                        .where(
                            SocialPost.account_id.in_(accounts),
                            SocialPost.fetched_at < post_cutoff,
                            SocialPost.caption_excerpt.is_not(None) | SocialPost.raw.is_not(None),
                        )
                        .values(caption_excerpt=None, raw=None)
                    )
                ),
                "pages_stripped": _rows(
                    db.execute(
                        update(Source)
                        .where(
                            Source.tenant_id == tenant.id,
                            Source.fetched_at < page_cutoff,
                            Source.text.is_not(None),
                        )
                        .values(text=None, raw=b"")
                    )
                ),
                "reports_deleted": _rows(
                    db.execute(
                        delete(Report).where(
                            Report.tenant_id == tenant.id, Report.created_at < report_cutoff
                        )
                    )
                ),
            }
            old_runs = select(ResearchRun.id).where(
                ResearchRun.tenant_id == tenant.id, ResearchRun.created_at < report_cutoff
            )
            counts["claims_deleted"] = _rows(
                db.execute(delete(Claim).where(Claim.run_id.in_(old_runs)))
            )
            late = [r for r in overdue(db) if r.tenant_id == tenant.id]
            counts["deletions_overdue"] = len(late)
            for request in late:
                log.warning("deletion request %s is past its 30-day deadline", request.id)
            if any(counts.values()):
                audit.record(
                    db, tenant_id=tenant.id, user_id=None, action="retention.run", details=counts
                )
            results[str(tenant.id)] = counts
        db.execute(
            delete(LoginAttempt).where(LoginAttempt.attempted_at < now - dt.timedelta(days=1))
        )
        db.execute(delete(UserSession).where(UserSession.expires_at < now))
        db.commit()
    return results
