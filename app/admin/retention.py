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
from app.config import get_settings
from app.db.session import system_session
from app.models import (
    ChatThread,
    Claim,
    ImportBatch,
    LLMBatchItem,
    LoginAttempt,
    Report,
    ResearchRun,
    SearchCacheEntry,
    SocialAccount,
    SocialPost,
    Source,
    Tenant,
    UserSession,
)

log = logging.getLogger(__name__)
# An uploaded list never mapped keeps its whole file, contacts included (sec-8): cleared after
# this many days, so an abandoned upload is not a copy that erasure and retention miss.
ABANDONED_UPLOAD_DAYS = 7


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
            # Claims follow their reports (D35): a run row is reused by refreshes and rewrites,
            # so an old run can still back a briefing written last week. Keep its claims while
            # any report kept above points at it, and while the run is being worked on.
            old_runs = select(ResearchRun.id).where(
                ResearchRun.tenant_id == tenant.id,
                ResearchRun.created_at < report_cutoff,
                ResearchRun.status.not_in(("queued", "running")),
                ResearchRun.id.not_in(select(Report.run_id).where(Report.tenant_id == tenant.id)),
            )
            counts["claims_deleted"] = _rows(
                db.execute(delete(Claim).where(Claim.run_id.in_(old_runs)))
            )
            counts["uploads_cleared"] = _rows(
                db.execute(
                    update(ImportBatch)
                    .where(
                        ImportBatch.tenant_id == tenant.id,
                        ImportBatch.status == "uploaded",
                        ImportBatch.file_enc.is_not(None),
                        ImportBatch.created_at < now - dt.timedelta(days=ABANDONED_UPLOAD_DAYS),
                    )
                    .values(file_enc=None, status="failed")
                )
            )
            # Ask Culet chats follow the report period (D91), and with them any contact details
            # still waiting, encrypted, for a customer to be chosen.
            counts["chats_deleted"] = _rows(
                db.execute(
                    delete(ChatThread).where(
                        ChatThread.tenant_id == tenant.id, ChatThread.updated_at < report_cutoff
                    )
                )
            )
            # A model's batch answer quotes pages and drafts pitches: once charged (or failed)
            # and past the page period it is cleared like the pages (audit M7).
            counts["batch_answers_cleared"] = _rows(
                db.execute(
                    update(LLMBatchItem)
                    .where(
                        LLMBatchItem.tenant_id == tenant.id,
                        LLMBatchItem.answer.is_not(None),
                        LLMBatchItem.charged.is_(True) | (LLMBatchItem.status == "failed"),
                        LLMBatchItem.answered_at < page_cutoff,
                    )
                    .values(answer=None)
                )
            )
            # Cached search answers past their life go, not only when the same query is asked
            # again (audit M7).
            counts["search_cache_deleted"] = _rows(
                db.execute(
                    delete(SearchCacheEntry).where(
                        SearchCacheEntry.tenant_id == tenant.id,
                        SearchCacheEntry.created_at
                        < now - dt.timedelta(days=get_settings().search_cache_days),
                    )
                )
            )
            # A lookup nobody finished keeps the typed mobile and email no longer than a day.
            counts["chat_details_cleared"] = _rows(
                db.execute(
                    update(ChatThread)
                    .where(
                        ChatThread.tenant_id == tenant.id,
                        ChatThread.details_enc.is_not(None),
                        ChatThread.created_at < now - dt.timedelta(days=1),
                    )
                    .values(details_enc=None)
                )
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
