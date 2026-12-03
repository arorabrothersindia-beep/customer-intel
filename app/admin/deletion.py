"""Right-to-erasure workflow (FR-24): erase a customer within 30 days, including reports,
cached posts and pages. Cost ledgers and audit entries are kept but hold no personal data
(they reference the customer only by id, which is unlinked). Backups roll off on their
documented schedule (RUNBOOK)."""

import datetime as dt
import uuid
from typing import Any, cast

from sqlalchemy import CursorResult, Executable, delete, select, update
from sqlalchemy.orm import Session

from app import audit
from app.admin import erasure_log, suppression
from app.models import (
    ChatThread,
    Claim,
    Customer,
    DeletionRequest,
    ImportBatch,
    Report,
    ResearchRun,
    SocialAccount,
    SocialPost,
    Source,
)
from app.pii.crypto import PiiCipher
from app.research.queue import research_busy

DEADLINE = dt.timedelta(days=30)


class DeletionError(ValueError):
    pass


def request_deletion(
    db: Session,
    *,
    customer: Customer,
    reason: str,
    suppress: bool,
    user_id: uuid.UUID,
    ip: str | None,
) -> DeletionRequest:
    open_request = db.scalar(
        select(DeletionRequest).where(
            DeletionRequest.customer_id == customer.id, DeletionRequest.status == "pending"
        )
    )
    if open_request is not None:
        raise DeletionError("A deletion request for this customer is already open")
    batch = db.get(ImportBatch, customer.batch_id)
    now = dt.datetime.now(dt.UTC)
    request = DeletionRequest(
        tenant_id=customer.tenant_id,
        customer_id=customer.id,
        subject_label=f"row {customer.source_row} of {batch.file_name if batch else 'an upload'}"[
            :120
        ],
        requested_by=user_id,
        requested_at=now,
        due_at=now + DEADLINE,
        reason=(reason.strip() or "Erasure request")[:300],
        suppress=suppress,
    )
    db.add(request)
    db.flush()
    audit.record(
        db,
        tenant_id=customer.tenant_id,
        user_id=user_id,
        action="deletion.requested",
        target=str(request.id),
        ip=ip,
        details={"suppress": suppress},
    )
    return request


def erase(
    db: Session,
    cipher: PiiCipher,
    *,
    request: DeletionRequest,
    user_id: uuid.UUID | None,
    ip: str | None,
    log_entry: bool = True,
) -> dict[str, int]:
    if request.status != "pending" or request.customer_id is None:
        raise DeletionError("This request is already completed")
    customer = db.get(Customer, request.customer_id)
    if customer is None:
        raise DeletionError("Customer not found")
    keys = suppression.keys_for(db, cipher, customer) if request.suppress else []
    if log_entry:  # outside the database, so a restore cannot bring them back (audit M6)
        erasure_log.record(tenant_id=customer.tenant_id, customer_id=customer.id, suppress=keys)
    if request.suppress:
        for kind, value_hash in keys:
            suppression.add(
                db,
                cipher,
                tenant_id=customer.tenant_id,
                kind=kind,
                value_hash=value_hash,
                reason=f"Erasure request {request.id}",
                user_id=user_id,
                ip=ip,
                log_entry=False,  # already in the erasure log line above
            )

    counts = _remove(db, customer)
    request.status = "completed"
    request.completed_at = dt.datetime.now(dt.UTC)
    request.completed_by = user_id
    request.summary = counts
    audit.record(
        db,
        tenant_id=request.tenant_id,
        user_id=user_id,
        action="deletion.completed",
        target=str(request.id),
        ip=ip,
        details=counts,
    )
    return counts


def delete_company(
    db: Session, *, customer: Customer, user_id: uuid.UUID, ip: str | None
) -> dict[str, int]:
    """Delete a company the team does not need (D126), with the copies merged into it. Nobody
    asked to be forgotten: no opt-out is added, so it can be searched for and added again. What
    an earlier opt-out says stays. Cost ledgers and audit entries keep no more than an id."""
    if research_busy(db, customer.id):
        raise DeletionError("busy")
    family = [customer]  # then the copies merged into it, and into those
    for c in family:
        family += db.scalars(select(Customer).where(Customer.merged_into_id == c.id))
    family.reverse()
    ids = [c.id for c in family]
    waiting = select(DeletionRequest.id).where(
        DeletionRequest.customer_id.in_(ids), DeletionRequest.status == "pending"
    )
    if db.scalar(waiting.limit(1)) is not None:
        raise DeletionError("erasure_open")  # someone's request: Privacy completes it
    counts: dict[str, int] = {}
    tenant_id = customer.tenant_id
    for c in family:
        for name, n in _remove(db, c).items():
            counts[name] = counts.get(name, 0) + n
    for cid in ids:  # outside the database, so an older backup does not bring it back (M6)
        erasure_log.record(tenant_id=tenant_id, customer_id=cid, suppress=[])
    audit.record(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="customer.deleted",
        target=str(ids[-1]),
        ip=ip,
        details=counts,
    )
    return counts


def _remove(db: Session, customer: Customer) -> dict[str, int]:
    cid = customer.id
    counts: dict[str, int] = {}

    def run(name: str, statement: Executable) -> None:
        result = cast(CursorResult[Any], db.execute(statement))
        counts[name] = result.rowcount

    # Claims first: their evidence would otherwise block deleting pages and posts.
    run("claims", delete(Claim).where(Claim.customer_id == cid))
    run("reports", delete(Report).where(Report.customer_id == cid))
    run("research_runs", delete(ResearchRun).where(ResearchRun.customer_id == cid))
    account_ids = select(SocialAccount.id).where(SocialAccount.customer_id == cid)
    run("social_posts", delete(SocialPost).where(SocialPost.account_id.in_(account_ids)))
    run("social_accounts", delete(SocialAccount).where(SocialAccount.customer_id == cid))
    run("pages", delete(Source).where(Source.customer_id == cid))
    run("chats", delete(ChatThread).where(ChatThread.customer_id == cid))  # messages: CASCADE
    db.execute(update(Customer).where(Customer.merged_into_id == cid).values(merged_into_id=None))
    # Contact vault, quality issues, duplicates, feedback and call logs go with the customer
    # (CASCADE).
    run("customers", delete(Customer).where(Customer.id == cid))
    return counts


def overdue(db: Session) -> list[DeletionRequest]:
    now = dt.datetime.now(dt.UTC)
    return list(
        db.scalars(
            select(DeletionRequest).where(
                DeletionRequest.status == "pending", DeletionRequest.due_at < now
            )
        )
    )
