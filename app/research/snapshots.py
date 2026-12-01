"""Research snapshots (D115): an immutable record of what each research pass found.

Taken at the end of every pass (the last pipeline step) and never changed afterwards, so a
refresh adds history instead of overwriting it. Each snapshot holds the structured data that
change detection compares (app.research.changes), the changes found against the previous
snapshot rated by sales relevance, the fields carried forward because a source failed, and a
small copy of their logo.
"""

import base64
import datetime as dt
import hashlib
import io
import logging
import re
import uuid
from typing import Any, cast
from urllib.parse import urljoin

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crawl.fetcher import FetchError, PageFetcher, decode_body
from app.models import (
    AuditLog,
    Claim,
    Customer,
    Report,
    ResearchRun,
    ResearchSnapshot,
    SocialAccount,
    Source,
)
from app.research import changes
from app.research.company_profile import build_profile
from app.research.jewelry import BUSINESS_KINDS, TRADE_TOPICS, trade_topics
from app.research.places import google_profile
from app.research.social_signals import social_signals

log = logging.getLogger(__name__)

LOGO_EDGE = 128
LOGO_TYPES = (
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
    "image/x-icon",
    "image/vnd.microsoft.icon",
)
_PRICE = re.compile(r"from \$([\d,]+) to \$([\d,]+), typically about \$([\d,]+)")
_LOGO_IMG = re.compile(r"<img\b[^>]*?(?:class|id|alt|src)=[\"'][^\"']*logo[^\"']*[\"'][^>]*>", re.I)
_SRC = re.compile(r"\bsrc=[\"']([^\"']+)[\"']", re.I)
_ICON = re.compile(
    r"<link\b[^>]*rel=[\"'](?:apple-touch-icon|icon|shortcut icon)[\"'][^>]*href=[\"']([^\"']+)",
    re.I,
)


def build_data(db: Session, customer: Customer, run: ResearchRun) -> dict[str, Any]:
    """What this pass found, structured for comparison."""
    profile = build_profile(db, customer, run.id, contact=True)
    jewelry = profile.jewelry
    accounts = [a for a in customer_accounts(db, customer.id)]
    socials = {a.platform: a.url for a in accounts}
    bios: dict[str, str] = {}
    for a in accounts:
        meta: dict[str, Any] = a.profile_meta or {}
        if meta.get("bio"):
            bios[a.platform] = str(meta["bio"])
    followers = {a.platform: int(a.followers) for a in accounts if a.followers is not None}
    sourcing = list(
        db.scalars(
            select(Claim.text).where(
                Claim.run_id == run.id, Claim.field == "sourcing", Claim.status == "verified"
            )
        )
    )
    price_text = db.scalar(
        select(Claim.text)
        .where(Claim.run_id == run.id, Claim.field == "price", Claim.basis == "site")
        .limit(1)
    )
    price: dict[str, float] = {}
    if price_text and (m := _PRICE.search(price_text)):
        low, high, typical = (float(x.replace(",", "")) for x in m.groups())
        price = {"low": low, "high": high, "typical": typical}
    google = google_profile(db, customer.id) or {}
    signals = social_signals(db, customer.id, run.id, jewelry, dt.datetime.now(dt.UTC).date())
    report = db.scalar(
        select(Report)
        .where(Report.customer_id == customer.id)
        .order_by(Report.version.desc())
        .limit(1)
    )
    from app.reports.assessment import stores_in  # imported here: reports import research

    return {
        "name": customer.company_name,
        "website": profile.website,
        "contacts": sorted(e.value for e in profile.contact or []),
        "socials": socials,
        "bios": bios,
        "followers": followers,
        "categories": [TRADE_TOPICS[k] for k in trade_topics(jewelry)],
        "business_types": [BUSINESS_KINDS[k] for k in jewelry.kinds] if jewelry else [],
        "sourcing": sorted(sourcing),
        "store_count": stores_in(jewelry),
        "price_range": price,
        "google": {
            "rating": google.get("rating"),
            "count": google.get("rating_count"),
            "category": google.get("category"),
        }
        if google
        else {},
        "launches": [
            {"url": p.url, "day": p.day.isoformat(), "excerpt": p.excerpt[:140]}
            for p in signals.launches
        ],
        "description": report.summary if report else None,
    }


def customer_accounts(db: Session, customer_id: uuid.UUID) -> list[SocialAccount]:
    return list(
        db.scalars(
            select(SocialAccount).where(
                SocialAccount.customer_id == customer_id,
                SocialAccount.status == "accepted",
                SocialAccount.account_type != "personal",
            )
        )
    )


def logo_url(db: Session, customer: Customer) -> str | None:
    """Their logo's address from the stored homepage: an image named or classed "logo", else
    the touch icon or favicon. Read from the page already stored; nothing is fetched here."""
    site = customer.resolved_website if customer.website_status == "confirmed" else None
    if not site:
        return None
    page = db.scalar(
        select(Source)
        .where(
            Source.customer_id == customer.id,
            Source.adapter == "website:1",
            Source.http_status < 400,
        )
        .order_by(Source.fetched_at.desc())
        .limit(1)
    )
    if page is None or not page.raw:
        return None
    html = decode_body(page.raw, page.content_type)
    for found in _LOGO_IMG.finditer(html):
        src = _SRC.search(found.group(0))
        if src and not src.group(1).startswith("data:") and not src.group(1).endswith(".svg"):
            return urljoin(page.final_url, src.group(1))
    if icon := _ICON.search(html):
        return urljoin(page.final_url, icon.group(1))
    return None


def logo_image(fetcher: PageFetcher | None, url: str | None) -> tuple[bytes | None, str | None]:
    """A small PNG of the logo and its 64-bit average hash, or (None, None). Fetched through
    the crawler, so robots.txt and the address guard apply."""
    if fetcher is None or not url:
        return None, None
    try:
        got = fetcher.fetch(url, accept=LOGO_TYPES)
        if got.status >= 400 or got.truncated or not got.body:
            return None, None
        with Image.open(io.BytesIO(got.body)) as img:
            picture = img.convert("RGBA")
            picture.thumbnail((LOGO_EDGE, LOGO_EDGE))
            out = io.BytesIO()
            picture.save(out, "PNG")
            grey = img.convert("L").resize((8, 8))  # pyright: ignore[reportUnknownMemberType]
            pixels = list(cast(Any, grey.getdata()))
            mean = sum(pixels) / len(pixels)
            bits = "".join("1" if p >= mean else "0" for p in pixels)
            return out.getvalue(), f"{int(bits, 2):016x}"
    except (FetchError, OSError, ValueError, Image.DecompressionBombError):
        return None, None


def take_snapshot(
    db: Session,
    customer: Customer,
    run: ResearchRun,
    *,
    fetcher: PageFetcher | None = None,
    at: dt.datetime | None = None,
) -> ResearchSnapshot:
    """Record this pass and what changed since the last snapshot of this customer. `at`: when
    the pass finished, for one recorded afterwards (the backfill)."""
    previous = db.scalar(
        select(ResearchSnapshot)
        .where(ResearchSnapshot.customer_id == customer.id)
        .order_by(ResearchSnapshot.created_at.desc())
        .limit(1)
    )
    data = build_data(db, customer, run)
    url = logo_url(db, customer)
    png, digest = logo_image(fetcher, url)
    data["logo"] = {"url": url, "hash": digest} if digest else {}
    stale: list[str] = []
    found: list[dict[str, Any]] = []
    if previous is not None:
        data, stale = changes.carry_forward(previous.data, data)
        found = [c.as_dict() for c in changes.detect(previous.data, data)]
        if png is None and "logo" in stale:
            png = previous.logo_png
    report = db.scalar(
        select(Report.id)
        .where(Report.customer_id == customer.id)
        .order_by(Report.version.desc())
        .limit(1)
    )
    snapshot = ResearchSnapshot(
        tenant_id=customer.tenant_id,
        customer_id=customer.id,
        run_id=run.id,
        report_id=report,
        requested_by=_requested_by(db, customer, at),
        status=_status(run),
        data=data,
        changes=found,
        stale_fields=stale,
        logo_png=png,
        content_hash=hashlib.sha256(repr(sorted(data.items())).encode()).hexdigest(),
    )
    if at is not None:
        snapshot.created_at = at
    db.add(snapshot)
    db.flush()
    return snapshot


def _status(run: ResearchRun) -> str:
    """How the pass ended. The last step runs before the queue marks the run finished, so a
    run still "running" here is done, or partial when it has gaps, as the queue will set it."""
    if run.status != "running":
        return str(run.status)
    return "partial" if (run.gaps or {}).get("items") else "done"


# Audit actions that ask for research; opening a contact or adding a note does not.
ASKED = ("customer.added", "research.individual", "research.fetch_latest",
         "research.refresh_social", "research.after_profile", "research.auto_refresh")  # fmt: skip


def _requested_by(
    db: Session, customer: Customer, at: dt.datetime | None = None
) -> uuid.UUID | None:
    """Who asked for this research, from the audit log; None when nobody did (a scheduled
    refresh) or it was not recorded."""
    where = [AuditLog.target == str(customer.id), AuditLog.action.in_(ASKED)]
    if at is not None:
        where.append(AuditLog.created_at <= at)
    return db.scalar(
        select(AuditLog.user_id).where(*where).order_by(AuditLog.created_at.desc()).limit(1)
    )


def logo_data_uri(png: bytes | None) -> str | None:
    """For an <img>: the page's policy allows data: images, never outside ones."""
    return f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}" if png else None


def snapshot_step_hook(
    db: Session,
    customer: Customer,
    run: ResearchRun,
    fetcher: PageFetcher | None,
    at: dt.datetime | None = None,
) -> None:
    """Called at the end of a pass; a failure here never fails the research."""
    try:
        with db.begin_nested():
            take_snapshot(db, customer, run, fetcher=fetcher, at=at)
    except Exception:
        log.exception("snapshot failed for customer %s", customer.id)


def backfill(db: Session, fetcher: PageFetcher | None) -> int:
    """A first snapshot for every customer with research and no snapshot yet."""
    have = set(db.scalars(select(ResearchSnapshot.customer_id).distinct()))
    made = 0
    for run in db.scalars(
        select(ResearchRun)
        .where(ResearchRun.status.in_(("done", "partial")))
        .order_by(ResearchRun.created_at.desc())
    ):
        if run.customer_id in have:
            continue
        customer = db.get(Customer, run.customer_id)
        if customer is None:
            continue
        have.add(run.customer_id)
        # Dated when the research finished, never when this command ran (D120).
        snapshot_step_hook(db, customer, run, fetcher, run.finished_at or run.created_at)
        made += 1
    return made
