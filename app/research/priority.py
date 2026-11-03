"""Priority score (pipeline step 9): who to call first, 0-100, with the reason for every point.

Points come only from facts on record: the account's order history and segment, the confirmed
website, and jewellery-trade facts checked against their sources. Nothing is guessed; a
customer with little evidence simply scores lower, and the parts say why.
"""

import datetime as dt
from typing import Any

from sqlalchemy import func, select

from app.models import Claim
from app.reports.erp_facts import ERP_FIELD, recency
from app.research.company_profile import build_profile
from app.research.pipeline import StepContext, StepResult

# (points, reason) per component; the score is their sum, capped at 100.
_HISTORY = {
    "recent": (25, "ordered in the last two years"),
    "lapsed": (20, "a past customer to win back"),
    "never": (10, "has never ordered"),
}
_SEGMENT = {
    "wholesaler": (10, "wholesaler: buys in volume"),
    "etailer": (8, "online seller: steady demand for certified stones"),
    "retailer": (8, "retail jeweller"),
    "overseas": (5, "overseas buyer"),
}
_TRADE = (
    ("lab_grown", 15, "already sells lab-grown diamonds"),
    ("loose_diamonds", 10, "sells loose diamonds"),
    ("bridal", 10, "sells bridal and engagement jewellery"),
    ("signals", 5, "recent buying signal (new store, collection or hiring)"),
)


def score(
    *,
    last_sale: dt.date | None,
    segment_kind: str | None,
    website_confirmed: bool,
    trade: dict[str, bool],
    web_facts: int,
    today: dt.date,
) -> tuple[int, dict[str, Any]]:
    parts: list[dict[str, Any]] = []

    def add(points: int, reason: str) -> None:
        parts.append({"points": points, "reason": reason})

    add(*_HISTORY[recency(last_sale, today)])
    if segment_kind in _SEGMENT:
        add(*_SEGMENT[segment_kind])
    if website_confirmed:
        add(10, "website confirmed")
    for key, points, reason in _TRADE:
        if trade.get(key):
            add(points, reason)
    if web_facts:
        noun = "fact" if web_facts == 1 else "facts"
        add(min(web_facts, 10), f"{web_facts} verified {noun} found online")
    total = min(100, sum(p["points"] for p in parts))
    return total, {"parts": parts, "scored_at": today.isoformat()}


def priority_step(ctx: StepContext) -> StepResult:
    customer, run = ctx.customer, ctx.run
    profile = build_profile(ctx.db, customer, run.id)
    jewelry = profile.jewelry
    trade = {key: bool(jewelry and getattr(jewelry, key)) for key, _, _ in _TRADE}
    web_facts = ctx.db.scalar(
        select(func.count()).where(
            Claim.run_id == run.id, Claim.status == "verified", Claim.field != ERP_FIELD
        )
    )
    customer.priority_score, customer.priority_parts = score(
        last_sale=customer.last_sale_on,
        segment_kind=customer.segment_kind,
        website_confirmed=customer.website_status == "confirmed",
        trade=trade,
        web_facts=web_facts or 0,
        today=dt.datetime.now(dt.UTC).date(),
    )
    return StepResult()
