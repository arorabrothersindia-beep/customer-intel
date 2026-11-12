"""Facts from the seller's own customer record (the ERP export), as citable claims.

They are verified by definition (they are the seller's records), cite the file's own field as
their quote, and let the pitch speak to the account: how long it has been on the books, when it
last ordered, its segment and where it is. Contact details never become claims: the contact
person stays in the vault and the pitch addresses them as "[contact]".
"""

import datetime as dt
import re
import uuid
from typing import Literal

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session

from app.models import Claim, Customer, DataQualityIssue, Evidence, ImportBatch, ResearchRun

ERP_FIELD = "erp"
LAPSED_AFTER_DAYS = 730  # two years without an order

# "unknown": no date and no proof the file said "none" (no Last Sales column, or a date that
# could not be read). Never treated as "never": that would be a false fact (audit H2).
Recency = Literal["never", "lapsed", "recent", "unknown"]

# How to approach each kind of account: segment first, then order history. Buying terms are
# things to ask about, never offers (out-2): pitches promised memo, consignment, duties and
# payment terms the seller's product profile does not offer.
_SEGMENT_ANGLE = {
    "wholesaler": (
        "a wholesaler: talk steady supply of certified stones; ask how they buy (volume, memo "
        "or consignment) and how quickly they need stock replenished"
    ),
    "retailer": (
        "a retail jeweller: talk bridal and fashion assortment, what their shoppers ask for, "
        "certified stones and help with in-store selling"
    ),
    "etailer": (
        "an online seller: talk certified loose stones with images and video; ask whether they "
        "need drop-ship or fast shipping and a reliable feed of inventory"
    ),
    "overseas": (
        "an overseas buyer: talk certification accepted in their market; ask what export "
        "paperwork, shipping and duties involve for them and how they usually pay"
    ),
}
_RECENCY_ANGLE = {
    "never": (
        "They have never ordered from us: introduce {seller} and ask how they source "
        "lab-grown diamonds today. Do not thank them for past business."
    ),
    "lapsed": (
        "They have not ordered for over two years: reconnect, ask what changed, and lead with "
        "what is new. Do not imply they are an active customer."
    ),
    "recent": (
        "They ordered within the last two years: thank them, build on the relationship and "
        "suggest what to add next."
    ),
    "unknown": (
        "Their order history with us is not on file: ask how they source lab-grown diamonds "
        "today. Do not say whether they have or have not ordered from us before."
    ),
}


def recency(last_sale: dt.date | None, today: dt.date, *, blank_is_never: bool = False) -> Recency:
    """A date: recent or lapsed. No date: "never" only when the caller knows the file's Last
    Sales cell was blank (`history_of`), otherwise "unknown"."""
    if last_sale is None:
        return "never" if blank_is_never else "unknown"
    return "lapsed" if (today - last_sale).days > LAPSED_AFTER_DAYS else "recent"


def blank_is_never(db: Session, customer: Customer) -> bool:
    """True when this customer's file mapped a column to Last Sales and their cell was blank,
    not unreadable: only then does "no date" mean "never ordered"."""
    batch = db.get(ImportBatch, customer.batch_id) if customer.batch_id else None
    if batch is None or "last_sale" not in (batch.column_map or {}).values():
        return False
    unreadable = db.scalar(
        select(
            exists().where(
                DataQualityIssue.customer_id == customer.id,
                DataQualityIssue.code == "INVALID_DATE",
                DataQualityIssue.field == "last_sale",
            )
        )
    )
    return not unreadable


def history_of(db: Session, customer: Customer, today: dt.date) -> Recency:
    return recency(customer.last_sale_on, today, blank_is_never=blank_is_never(db, customer))


def _facts(customer: Customer, today: dt.date, history: Recency) -> list[tuple[str, str]]:
    """(claim text, quote) pairs. The quote is the record field the claim rests on."""
    facts: list[tuple[str, str]] = []
    trading, legal = customer.trading_name, customer.legal_name
    if trading and legal and trading != legal:
        facts.append(
            (f"Trades as {trading}; the account is registered to {legal}.",
             f"Name: {customer.company_name}")
        )  # fmt: skip
    if customer.segment:
        facts.append((f"Is in our {customer.segment} segment.", f"Segment: {customer.segment}"))
    if customer.created_on:
        facts.append(
            (f"Has been in our customer records since {customer.created_on:%B %Y}.",
             f"DateIn: {customer.created_on:%Y-%m-%d}")
        )  # fmt: skip
    if customer.last_sale_on:
        months = (today - customer.last_sale_on).days // 30
        facts.append(
            (f"Last ordered from us on {customer.last_sale_on:%d %B %Y}, about {months} "
             "months ago.", f"Last Sales: {customer.last_sale_on:%Y-%m-%d}")
        )  # fmt: skip
    elif history == "never":  # the file had the column and this cell was blank
        facts.append(("Has no order from us on record.", "Last Sales: (blank)"))
    place = ", ".join(p for p in (customer.city, customer.region, customer.country) if p)
    if place:
        facts.append((f"Is based in {place}.", f"City/State/Country: {place}"))
    return facts


def erp_claims(db: Session, customer: Customer, run: ResearchRun) -> list[tuple[Claim, str]]:
    """The record as it is now, as claims with their quotes: built, not yet written, so the
    report step can ask the model first and write after (audit M13)."""
    now = dt.datetime.now(dt.UTC)
    return [
        (Claim(
            id=uuid.uuid4(), tenant_id=customer.tenant_id, run_id=run.id,
            customer_id=customer.id, field=ERP_FIELD, text=text, status="verified", basis="erp",
            reasoning="From the uploaded customer file", self_reported=False, observed_at=now,
        ), quote)
        for text, quote in _facts(customer, now.date(), history_of(db, customer, now.date()))
    ]  # fmt: skip


def save_erp_claims(db: Session, run: ResearchRun, built: list[tuple[Claim, str]]) -> None:
    """Replace this run's ERP claims with `built`."""
    db.execute(delete(Claim).where(Claim.run_id == run.id, Claim.field == ERP_FIELD))
    for claim, quote in built:
        db.add(claim)
        db.flush()
        db.add(
            Evidence(
                tenant_id=claim.tenant_id,
                claim_id=claim.id,
                source_type="erp",
                quote=quote[:600],
                quote_found=True,
                accessed_at=claim.observed_at,
            )
        )


def add_erp_claims(db: Session, customer: Customer, run: ResearchRun) -> list[Claim]:
    """Replace this run's ERP claims with the record as it is now."""
    built = erp_claims(db, customer, run)
    save_erp_claims(db, run, built)
    return [claim for claim, _ in built]


_LEGAL_SUFFIX = re.compile(
    r"[\s,]+(llc|l\.l\.c\.?|inc\.?|incorporated|ltd\.?|limited|corp\.?|corporation|co\.|"
    r"llp|plc|gmbh|pvt\.? ltd\.?|private limited)$",
    re.IGNORECASE,
)


def spoken_name(account_name: str) -> str:
    """The seller's name as a caller says it: "LGD USA LLC" -> "LGD USA"."""
    name = account_name.strip()
    while (short := _LEGAL_SUFFIX.sub("", name)) != name and short:
        name = short
    return name


def tailoring(
    customer: Customer, today: dt.date, seller: str, history: Recency | None = None
) -> str:
    """Guidance for the pitch: who calls, who this account is to us and how to open. The
    seller's name comes from the account, never from the prompt (pitches once said "Now and
    Forever", a brand, where Finn's team introduces itself as LGD USA)."""
    kind = customer.segment_kind or ""
    angle = _SEGMENT_ANGLE.get(kind, "a jewellery business: find out how they buy and sell")
    approach = _RECENCY_ANGLE[history or recency(customer.last_sale_on, today)].format(
        seller=seller
    )
    return (
        f"The caller is from {seller}. This account is {angle}. {approach} "
        f"Today is {today:%d %B %Y}."
    )
