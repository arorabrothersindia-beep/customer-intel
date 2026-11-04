"""Profile review queue actions (FR-8): a lead accepts, rejects or adds a profile."""

import datetime as dt
import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.models import Customer, SocialAccount
from app.social.urls import parse_profile


class ProfileReviewError(ValueError):
    pass


def decide_profile(
    db: Session,
    *,
    account: SocialAccount,
    action: Literal["accept", "reject"],
    user_id: uuid.UUID,
    ip: str | None,
) -> None:
    if action == "accept" and account.account_type == "personal":
        raise ProfileReviewError("Personal accounts are never analyzed")
    machine = {"status": account.status, "score": account.match_score}  # before the override (D73)
    account.status = "accepted" if action == "accept" else "rejected"
    account.decided_by = user_id
    account.decided_at = dt.datetime.now(dt.UTC)
    audit.record(
        db,
        tenant_id=account.tenant_id,
        user_id=user_id,
        action=f"profile.{action}ed",
        target=str(account.id),
        ip=ip,
        details={"platform": account.platform, "machine": machine},
    )


def add_profile(
    db: Session, *, customer: Customer, url: str, user_id: uuid.UUID, ip: str | None
) -> SocialAccount:
    ref = parse_profile(url)
    if ref is None:
        raise ProfileReviewError(
            "Not a profile link. Use the profile's own address, e.g. https://www.instagram.com/name/"
        )
    if ref.personal:
        raise ProfileReviewError("Personal accounts are never analyzed")
    account = db.scalar(
        select(SocialAccount).where(
            SocialAccount.customer_id == customer.id,
            SocialAccount.platform == ref.platform,
            SocialAccount.handle == ref.handle,
        )
    )
    if account is None:
        account = SocialAccount(
            tenant_id=customer.tenant_id,
            customer_id=customer.id,
            platform=ref.platform,
            handle=ref.handle,
            url=ref.url,
            match_score=1.0,
            status="accepted",
            discovered_via="manual",
            match_signals={"manual": True},
        )
        db.add(account)
    account.status = "accepted"
    account.decided_by = user_id
    account.decided_at = dt.datetime.now(dt.UTC)
    db.flush()
    audit.record(
        db,
        tenant_id=customer.tenant_id,
        user_id=user_id,
        action="profile.added",
        target=str(account.id),
        ip=ip,
        details={"platform": ref.platform},
    )
    return account
