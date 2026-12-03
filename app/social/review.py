"""Profile review queue actions (FR-8): a lead accepts, rejects or adds a profile."""

import datetime as dt
import uuid
from collections import defaultdict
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


def undecided(db: Session, customer: Customer) -> dict[str, list[SocialAccount]]:
    """The pages a person has to accept or remove, by platform (D123): any Culet was not sure
    of, and every one it accepted by itself on a platform where there are several."""
    by_platform: dict[str, list[SocialAccount]] = defaultdict(list)
    for account in db.scalars(
        select(SocialAccount)
        .where(
            SocialAccount.customer_id == customer.id,
            SocialAccount.status != "rejected",
            SocialAccount.account_type != "personal",
        )
        .order_by(SocialAccount.platform, SocialAccount.match_score.desc())
    ):
        by_platform[account.platform].append(account)
    out: dict[str, list[SocialAccount]] = {}
    for platform, accounts in by_platform.items():
        unsure = any(a.status == "review" for a in accounts) or len(accounts) > 1
        asked = [a for a in accounts if a.status == "review" or a.decided_by is None]
        if unsure and asked:
            out[platform] = asked
    return out


def decide_many(
    db: Session,
    *,
    customer: Customer,
    choices: dict[str, str],
    user_id: uuid.UUID,
    ip: str | None,
) -> bool:
    """Accept or remove several pages at once; anything not waiting for a decision is left as
    it is. True when what research may read changed, so the details should be written again."""
    changed = False
    for accounts in undecided(db, customer).values():
        for account in accounts:
            choice = choices.get(str(account.id))
            if choice not in ("accept", "reject"):
                continue
            before = account.status
            decide_profile(
                db, account=account, action="accept" if choice == "accept" else "reject",
                user_id=user_id, ip=ip,
            )  # fmt: skip
            changed = changed or (account.status == "accepted") != (before == "accepted")
    return changed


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
