"""What a customer's own website shows by its build, not its words (D114): the diamond feed
behind its diamond search (RapNet, IDEX, Nivoda, VDB), a ring builder, the shop platform,
customer financing, a careers page, the trade shows it names, and the price range of what it
sells.

Found by plain patterns in the pages Culet already stored from their confirmed website, so it
costs nothing and the same pages always give the same facts. Each becomes a verified fact
(basis "site") with the exact snippet as its quote and the page it was on, so the briefing
numbers it, and the pitch and the business potential can cite it like any other fact.
"""

import datetime as dt
import re
import statistics
from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.crawl.fetcher import decode_body
from app.intake.normalize import is_listing_host
from app.models import Claim, Customer, Evidence, ResearchRun, Source

WEBSITE_ADAPTER = "website:1"  # app.research.pipeline's, repeated here to avoid a cycle
BASIS = "site"
QUOTE_CHARS = 120


@dataclass(frozen=True)
class Sign:
    key: str
    field: str  # the claim field it is filed under
    pattern: re.Pattern[str]
    text: str  # the fact; "{0}" is the matched name


def _p(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.I)


SIGNS: tuple[Sign, ...] = (
    Sign("rapnet", "sourcing", _p(r"rapnet"), "Their website shows diamond listings from RapNet."),
    Sign("idex", "sourcing", _p(r"idexonline"), "Their website shows diamond listings from IDEX."),
    Sign("nivoda", "sourcing", _p(r"nivoda"), "Their website's diamond search uses Nivoda."),
    Sign("vdb", "sourcing", _p(r"vdbapp|virtualdiamondboutique"),
         "Their website's diamond search uses VDB (Virtual Diamond Boutique)."),
    Sign("ring_builder", "sourcing",
         _p(r"ring[- ]?builder|build your (?:own )?ring|design your (?:own )?ring"),
         "Their website has a ring builder where shoppers pick a loose diamond and a setting."),
    Sign("diamond_search", "sourcing",
         _p(r"(?:loose[- ])?diamond[- ]search|search (?:our )?(?:loose )?diamonds"),
         "Their website has a loose diamond search."),
    Sign("shopify", "channel", _p(r"cdn\.shopify\.com|myshopify\.com"),
         "Their online store runs on Shopify."),
    Sign("woocommerce", "channel", _p(r"woocommerce"), "Their online store runs on WooCommerce."),
    Sign("bigcommerce", "channel", _p(r"bigcommerce"), "Their online store runs on BigCommerce."),
    Sign("financing", "channel", _p(r"\b(affirm|synchrony|klarna|afterpay|acima|katapult)\b"),
         "They offer customer financing through {0}."),
    Sign("careers", "activity",
         _p(r"\bcareers\b|join our team|we(?:'|\u2019)?re hiring|now hiring|job openings"),
         "Their website has a careers or hiring page."),
    Sign("trade_show", "activity",
         _p(r"\b(jck(?: las vegas)?|couture show|vicenza ?oro|hong kong (?:international )?"
            r"jewel(?:le)?ry show|centurion|tucson gem)\b"),
         "Their website mentions the {0} trade show."),
)  # fmt: skip

_NAMES = {"affirm": "Affirm", "synchrony": "Synchrony", "klarna": "Klarna",
          "afterpay": "Afterpay", "acima": "Acima", "katapult": "Katapult"}  # fmt: skip
_PRICE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d{2,7})(?:\.\d{2})?(?!\d)")
MIN_PRICES = 5


@dataclass
class SiteFact:
    field: str
    text: str
    quote: str
    page: Source


def _pages(db: Session, customer: Customer) -> list[Source]:
    """The newest copy of each stored page of their confirmed website."""
    site = customer.resolved_website if customer.website_status == "confirmed" else None
    if not site or is_listing_host(urlsplit(site).hostname):
        return []
    host = (urlsplit(site).hostname or "").removeprefix("www.")
    rows = db.scalars(
        select(Source)
        .where(Source.customer_id == customer.id, Source.adapter == WEBSITE_ADAPTER,
               Source.http_status < 400)
        .order_by(Source.fetched_at.desc())
    ).all()  # fmt: skip
    seen: set[str] = set()
    pages: list[Source] = []
    for page in rows:
        if (urlsplit(page.final_url).hostname or "").removeprefix("www.") != host:
            continue
        if page.final_url not in seen:
            seen.add(page.final_url)
            pages.append(page)
    return pages


_TAG = re.compile(r"<[^>]*>")
_ENTITY = re.compile(r"&(?:quot|amp|#3[49]|apos|lt|gt);")


def _tidy(code: str) -> str:
    """A piece of page code with its tags and entities taken out, for a readable quote. A
    tag cut in half at either end keeps its address, which is often the evidence itself."""
    text = _ENTITY.sub(" ", _TAG.sub(" ", code)).replace("<", " ").replace(">", " ")
    return " ".join(text.split())[:QUOTE_CHARS]


def _snippet(body: str, start: int, end: int) -> str:
    lo, hi = max(0, start - 40), min(len(body), end + 40)
    return " ".join(body[lo:hi].split())[:QUOTE_CHARS]


def site_facts(db: Session, customer: Customer) -> list[SiteFact]:
    """The facts their website's build shows, one per sign, from the first page showing it."""
    found: list[SiteFact] = []
    pages = _pages(db, customer)
    for sign in SIGNS:
        for page in pages:
            # The words a visitor reads make the better quote; the page's code only when the
            # sign is not in its text (a Shopify store, a feed's script).
            text = page.text or ""
            m = sign.pattern.search(text)
            if m is not None:
                quote = _snippet(text, m.start(), m.end())
            else:
                code = decode_body(page.raw, page.content_type) if page.raw else ""
                m = sign.pattern.search(code)
                if m is None:
                    continue
                # Only in the page's code (a Shopify store, a feed's script): quote the code
                # around it with the tags taken out, so a person can read it.
                quote = _tidy(code[max(0, m.start() - 80) : m.end() + 80])
            name = m.group(1) if m.groups() else ""
            label = _NAMES.get(name.casefold(), name.upper() if len(name) <= 4 else name.title())
            found.append(SiteFact(sign.field, sign.text.format(label), quote, page))
            break
    price = price_fact(pages)
    if price:
        found.append(price)
    return found


def price_fact(pages: list[Source]) -> SiteFact | None:
    """The range of prices their pages show, when there are enough to mean something."""
    best: tuple[list[float], Source, str] | None = None
    every: list[float] = []
    for page in pages:
        text = page.text or ""
        values = [float(v.replace(",", "")) for v in _PRICE.findall(text)]
        values = [v for v in values if 20 <= v <= 2_000_000]  # "$5 off" is not a price
        every += values
        if values and (best is None or len(values) > len(best[0])):
            m = _PRICE.search(text)
            best = (values, page, _snippet(text, m.start(), m.end()) if m else "")
    if best is None or len(every) < MIN_PRICES:
        return None
    low, high, typical = min(every), max(every), statistics.median(every)
    text = (f"Prices on their website run from ${low:,.0f} to ${high:,.0f}, typically about "
            f"${typical:,.0f} ({len(every)} prices seen).")  # fmt: skip
    return SiteFact("price", text, best[2], best[1])


def store_site_facts(db: Session, customer: Customer, run: ResearchRun) -> int:
    """Replace this run's site facts with what the stored pages show now."""
    old = db.scalars(select(Claim.id).where(Claim.run_id == run.id, Claim.basis == BASIS)).all()
    if old:
        db.execute(delete(Evidence).where(Evidence.claim_id.in_(old)))
        db.execute(delete(Claim).where(Claim.id.in_(old)))
    now = dt.datetime.now(dt.UTC)
    facts = site_facts(db, customer)
    for fact in facts:
        claim = Claim(
            tenant_id=customer.tenant_id, run_id=run.id, customer_id=customer.id,
            field=fact.field, text=fact.text, status="verified", basis=BASIS,
            reasoning="Found in the page's own code or text by Culet's site check (D114)",
            self_reported=True, observed_at=fact.page.fetched_at, stale=False,
        )  # fmt: skip
        db.add(claim)
        db.flush()
        db.add(Evidence(tenant_id=customer.tenant_id, claim_id=claim.id, source_type="page",
                        page_id=fact.page.id, quote=fact.quote, quote_found=True,
                        accessed_at=now))  # fmt: skip
    return len(facts)


def backfill(db: Session) -> tuple[int, int]:
    """Add site facts to the run behind each customer's latest briefing (stored pages only:
    no fetches, no model calls). Returns (customers with any, facts added)."""
    from app.models import Report  # imported here: reports import research modules

    latest = db.execute(
        select(Report.customer_id, Report.run_id).order_by(Report.customer_id,
                                                           Report.version.desc())
    ).all()  # fmt: skip
    seen: set[object] = set()
    customers = facts = 0
    for customer_id, run_id in latest:
        if customer_id in seen:
            continue
        seen.add(customer_id)
        customer, run = db.get(Customer, customer_id), db.get(ResearchRun, run_id)
        if customer is None or run is None:
            continue
        added = store_site_facts(db, customer, run)
        customers += bool(added)
        facts += added
    return customers, facts
