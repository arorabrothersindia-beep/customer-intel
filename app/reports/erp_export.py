"""The ERP export, returned enriched: every original column as uploaded, then the research.

The original cells come from the encrypted copy of each row (contact details included), so
this export is for leads and admins only and every download is audited by the caller.
"""

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Customer,
    CustomerPii,
    DataQualityIssue,
    Report,
    ResearchRun,
    SocialAccount,
)
from app.pii.crypto import PiiCipher
from app.pii.vault import read_raw_row
from app.reports.erp_facts import recency
from app.reports.exports import to_xlsx
from app.research.company_profile import build_profile
from app.sources.base import as_dict

EXTRA_COLUMNS = [
    "CI Priority rank", "CI Priority", "CI Priority reasons", "CI Trading name", "CI Segment",
    "CI Order history", "CI Website", "CI Website confidence", "CI Website method",
    "CI Website evidence", "CI Diamond type", "CI Business model", "CI Price tier",
    "CI Social profiles", "CI Summary", "CI Opener", "CI Talking points", "CI Personal points",
    "CI Call script", "CI Brief basis", "CI Research status", "CI Gaps", "CI Missing data",
    "CI Cost (INR)", "CI Report URL", "CI Customer id",
]  # fmt: skip


def _lines(value: Any) -> str | None:
    """Pitch lines as a bulleted cell ("•", not "-": a leading dash reads as a formula)."""
    items: list[Any] = [value] if isinstance(value, dict) else list(value or [])
    texts = [str(text) for item in items if (text := as_dict(item).get("text"))]
    return "\n".join(f"• {t}" for t in texts) or None


def _basis(pitch: dict[str, Any], run: ResearchRun | None) -> str | None:
    """What the brief rests on, also when no pitch could be written."""
    if pitch.get("basis"):
        return str(pitch["basis"])
    if run is None:
        return None
    if any(g.startswith("ERP-only brief") for g in run.gaps.get("items", [])):
        return "erp_only"
    return "web" if run.status in ("done", "partial") else None


def batch_customers(db: Session, batch_id: uuid.UUID) -> list[Customer]:
    return list(
        db.scalars(
            select(Customer)
            .where(Customer.batch_id == batch_id, Customer.status != "merged")
            .order_by(Customer.source_row)
        )
    )


def ranked(customers: list[Customer]) -> dict[uuid.UUID, int]:
    """Rank by priority, highest first; unscored customers are not ranked."""
    scored = sorted(
        (c for c in customers if c.priority_score is not None),
        key=lambda c: (-(c.priority_score or 0), c.source_row),
    )
    return {c.id: rank for rank, c in enumerate(scored, start=1)}


def erp_export(
    db: Session, cipher: PiiCipher, batch_id: uuid.UUID, base_url: str
) -> tuple[bytes, int]:
    """(xlsx bytes, rows). Original columns first, in the file's own order."""
    customers = batch_customers(db, batch_id)
    ranks = ranked(customers)
    originals: list[dict[str, str]] = []
    headers: list[str] = []
    for customer in customers:
        pii = db.get(CustomerPii, customer.id)
        raw = read_raw_row(cipher, pii) if pii else {}
        originals.append(raw)
        headers.extend(h for h in raw if h not in headers)
    today = dt.datetime.now(dt.UTC).date()
    rows: list[list[Any]] = []
    for customer, raw in zip(customers, originals, strict=True):
        run = db.scalar(
            select(ResearchRun)
            .where(ResearchRun.customer_id == customer.id)
            .order_by(ResearchRun.created_at.desc())
            .limit(1)
        )
        report = db.scalar(
            select(Report)
            .where(Report.customer_id == customer.id)
            .order_by(Report.version.desc())
            .limit(1)
        )
        pitch: dict[str, Any] = dict(report.pitch or {}) if report else {}
        jewelry = build_profile(db, customer, run.id if run else None, contact=False).jewelry
        signals = customer.website_signals or {}
        profiles = db.scalars(
            select(SocialAccount.url).where(
                SocialAccount.customer_id == customer.id, SocialAccount.status == "accepted"
            )
        ).all()
        missing = db.scalars(
            select(DataQualityIssue.suggestion).where(
                DataQualityIssue.customer_id == customer.id,
                DataQualityIssue.resolved.is_(False),
            )
        ).all()
        reasons = [
            f"+{p['points']} {p['reason']}"
            for p in (customer.priority_parts or {}).get("parts", [])
        ]
        extras: list[Any] = [
            ranks.get(customer.id), customer.priority_score, "; ".join(reasons) or None,
            customer.trading_name, customer.segment, recency(customer.last_sale_on, today),
            customer.resolved_website, customer.website_confidence,
            signals.get("method") or customer.website_source,
            "; ".join(signals.get("evidence", [])) or None,
            jewelry.diamond_type if jewelry else None,
            jewelry.business_model if jewelry else None,
            jewelry.price_tier if jewelry else None,
            " ".join(profiles) or None, report.summary if report else None,
            _lines(pitch.get("opener")), _lines(pitch.get("talking_points")),
            _lines(pitch.get("personal_points")), _lines(pitch.get("call_script")),
            _basis(pitch, run), run.status if run else "not researched",
            "; ".join(run.gaps.get("items", [])) if run else None,
            "; ".join(dict.fromkeys(missing)) or None,
            float(run.cost_inr) if run else 0.0,
            f"{base_url}/customers/{customer.id}/report" if report else None,
            str(customer.id),
        ]  # fmt: skip
        rows.append([raw.get(h) or None for h in headers] + extras)
    return to_xlsx(headers + EXTRA_COLUMNS, rows, "Customers"), len(rows)
