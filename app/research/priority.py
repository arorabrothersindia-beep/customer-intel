"""Priority score (pipeline step 9): who to call first, 0-100, with the reason for every point.

Points come only from facts on record: the account's order history and segment, the confirmed
website, and jewellery-trade facts checked against their sources. Nothing is guessed; a
customer with little evidence simply scores lower, and the parts say why.
"""

import datetime as dt
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.intake.normalize import is_listing_host
from app.models import Claim, Customer, Report
from app.reports.erp_facts import ERP_FIELD, Recency, history_of, recency
from app.research.company_profile import build_profile
from app.research.jewelry import trade_topics
from app.research.pipeline import StepContext, StepResult

# (points, reason) per component; the score is their sum, capped at 100.
_HISTORY = {
    "recent": (25, "ordered in the last two years"),
    "lapsed": (20, "a past customer to win back"),
    "never": (10, "has never ordered"),
    "unknown": (10, "order history not on file"),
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
    history: Recency | None = None,
) -> tuple[int, dict[str, Any]]:
    parts: list[dict[str, Any]] = []

    def add(points: int, reason: str) -> None:
        parts.append({"points": points, "reason": reason})

    add(*_HISTORY[history or recency(last_sale, today)])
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


def rank(ctx: StepContext) -> None:
    """Score the customer from what is known so far."""
    customer, run = ctx.customer, ctx.run
    profile = build_profile(ctx.db, customer, run.id, contact=False)
    jewelry = profile.jewelry
    trade = {key: bool(jewelry and getattr(jewelry, key)) for key, _, _ in _TRADE}
    web_facts = ctx.db.scalar(
        select(func.count()).where(
            Claim.run_id == run.id, Claim.status == "verified", Claim.field != ERP_FIELD
        )
    )
    customer.priority_score, parts = score(
        last_sale=customer.last_sale_on,
        history=history_of(ctx.db, customer, dt.datetime.now(dt.UTC).date()),
        segment_kind=customer.segment_kind,
        # A social page or directory listing is not their own website (D74, out-8).
        website_confirmed=customer.website_status == "confirmed"
        and not is_listing_host(urlsplit(customer.resolved_website or "").hostname),
        trade=trade,
        web_facts=web_facts or 0,
        today=dt.datetime.now(dt.UTC).date(),
    )
    customer.priority_parts = {**parts, "trade": trade_topics(jewelry)}  # for the list filter


def priority_step(ctx: StepContext) -> StepResult:
    rank(ctx)
    # The pass is complete: keep an immutable record of it and what changed (D115).
    from app.research.snapshots import snapshot_step_hook  # local: it imports this module

    snapshot_step_hook(ctx.db, ctx.customer, ctx.run, getattr(ctx, "fetcher", None))
    return StepResult()


def backfill_trade(db: Session) -> int:
    """Save trade topics for customers scored before D74, from the run behind their latest
    briefing: stored facts only, no searches or model calls. Returns how many changed."""
    latest = (
        select(Report.customer_id, func.max(Report.version).label("version"))
        .group_by(Report.customer_id)
        .subquery()
    )
    rows = db.execute(
        select(Customer, Report.run_id)
        .join(latest, latest.c.customer_id == Customer.id)
        .join(
            Report,
            (Report.customer_id == latest.c.customer_id) & (Report.version == latest.c.version),
        )
    ).all()
    changed = 0
    for customer, run_id in rows:
        topics = trade_topics(build_profile(db, customer, run_id, contact=False).jewelry)
        parts = dict(customer.priority_parts or {})
        if parts.get("trade") == topics:
            continue
        customer.priority_parts = {**parts, "trade": topics}
        changed += 1
    return changed
