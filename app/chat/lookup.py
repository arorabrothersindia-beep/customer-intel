"""Find customers from whatever a person knows about them (D91).

A typed email or mobile number is normalized exactly as an import would, turned into its blind
index and compared with the vault's index: it is never stored, logged or sent anywhere. The
website and a business email's domain are compared with the customer's domain and confirmed
website; the company name with the matching key, then fuzzily.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from functools import lru_cache

from rapidfuzz import fuzz
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import audit
from app.intake.erp import clean_name
from app.intake.normalize import (
    company_key,
    is_free_mail,
    normalize_country,
    normalize_email,
    normalize_phone,
    normalize_website,
)
from app.intake.quality import postcode_of
from app.models import Customer, CustomerPii
from app.pii.crypto import PiiCipher
from app.pii.vault import read_address
from app.research.website import registrable

# Match strengths: an exact contact or domain match beats any name similarity, and an exact
# name or address beats a similar one (D92: ties used to let a near name outrank the exact one).
STRENGTH = {"account": 110, "email": 100, "phone": 100, "website": 90, "address": 95,
            "building": 75,
            "email_domain": 80, "name": 75, "similar_name": 60, "name_part": 55}  # fmt: skip
REASONS = {
    "account": "Same account ID",
    "email": "Same email",
    "phone": "Same mobile number",
    "website": "Same website",
    "address": "Same address",
    "building": "Same building",
    "email_domain": "Email on their website's domain",
    "name": "Same company name",
    "similar_name": "Similar company name",
    "name_part": "Part of the company name",
}
NAME_THRESHOLD = 85
WORD_THRESHOLD = 85  # one typed word against one of theirs: "jewls" ~ "jewels"
MAX_MATCHES = 8
# Trade and company words too common to identify anyone on their own.
_STOP = {"and", "the", "of", "co", "inc", "llc", "ltd", "pvt", "corp", "company", "group",
         "international", "jewel", "jewels", "jeweler", "jewelers", "jeweller", "jewellers",
         "jewelry", "jewellery", "diamond", "diamonds", "gem", "gems", "gold", "silver",
         "designs", "fine", "wholesale"}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Details:
    """What the person typed. Phone and email live only in memory, for matching."""

    company: str | None = None
    phone: str | None = None
    website: str | None = None
    email: str | None = None
    country: str | None = None
    address: str | None = None  # a contact detail too: matched on this server only
    city: str | None = None
    account_id: str | None = None  # their ID in the team's own system, e.g. FROSTCO

    @property
    def empty(self) -> bool:
        return not any(
            (self.company, self.phone, self.website, self.email, self.address, self.account_id)
        )


@dataclass(slots=True)
class Match:
    customer: Customer
    score: int = 0
    reasons: list[str] = field(default_factory=lambda: list[str]())

    def add(self, reason: str, score: int) -> None:
        if REASONS[reason] not in self.reasons:
            self.reasons.append(REASONS[reason])
        self.score = max(self.score, score) + (5 if self.score else 0)


@dataclass(frozen=True, slots=True)
class Problems:
    """Details that could not be read, said back to the person in plain words."""

    items: tuple[str, ...] = ()


_PLAIN_EMAIL = re.compile(r"[^@\s]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+")


def read_email(value: str | None) -> tuple[str | None, str | None]:
    """(email, domain) as an import would store it; a well-formed address the strict check
    refuses (a reserved test domain, say) is still compared, lowercased."""
    email, domain, _ = normalize_email(value)
    if email:
        return email, domain
    text = (value or "").strip().casefold()
    if _PLAIN_EMAIL.fullmatch(text):
        return text, text.rsplit("@", 1)[1]
    return None, None


def _host(url: str | None) -> str | None:
    return normalize_website(url)[1] if url else None


def phone_candidates(db: Session, phone: str, country: str | None) -> list[str]:
    """E.164 forms to try: as typed with "+", else with the given country, else with each
    country this tenant's customers are in (most common first)."""
    number, issue = normalize_phone(phone, country)
    if number:
        return [number]
    if issue != "PHONE_NEEDS_COUNTRY":
        return []
    countries = db.scalars(
        select(Customer.country)
        .where(Customer.country.is_not(None))
        .group_by(Customer.country)
        .order_by(func.count().desc())
        .limit(40)  # every country on file, most common first (D92: 6 missed AE, IN, DE)
    ).all()
    found: list[str] = []
    for code in countries:
        candidate, _ = normalize_phone(phone, code)
        if candidate and candidate not in found:
            found.append(candidate)
    return found


def read_details(details: Details) -> Problems:
    problems: list[str] = []
    if details.email and read_email(details.email)[0] is None:
        problems.append("That email address doesn't look right.")
    if details.website and _host(details.website) is None:
        problems.append("That website doesn't look like a web address.")
    if details.country and normalize_country(details.country) is None:
        problems.append("That country isn't one I know.")
    return Problems(tuple(problems))


_PHONE_LIKE = re.compile(
    r"(?:tel|ph|phone|mob|mobile)?\s*[:.]?\s*\+?[\d\s().\-/]{7,}(?:\s*(?:x|ext\.?)\s*\d+)?", re.I
)


def _kind(value: str) -> str | None:
    """What a typed value is, whatever box it was typed in."""
    text = value.strip()
    if not text:
        return None
    if "@" in text and read_email(text)[0]:
        return "email"
    if _PHONE_LIKE.fullmatch(text) and len(re.sub(r"\D", "", text)) >= 7:
        return "phone"
    host = _host(text) if " " not in text and "." in text else None
    if host and re.search(r"[a-z0-9-]{2,}\.[a-z]{2,}$", host):  # "A.S.I.R." is not a site
        return "website"
    return None


def route(details: Details) -> Details:
    """Put values typed into the wrong box where they belong (D92): a website, email or number
    in Company name, an email in Website, a website in Email. A pasted line in Company name
    ("Acme Jewels, acme.com, +1 415 555 0100") is split and each part goes to its box; what is
    left is the name. A box already filled is never overwritten."""
    slots: dict[str, str | None] = {
        "company": details.company, "website": details.website, "email": details.email,
        "phone": details.phone,
    }  # fmt: skip

    def place(kind: str, value: str) -> bool:
        if not slots.get(kind):
            slots[kind] = value.strip()
            return True
        return False

    if details.company:
        rest: list[str] = []
        for piece in re.split(r"[,;\n|]+", details.company):
            kind = _kind(piece)
            if kind and kind != "company" and place(kind, piece):
                continue
            if piece.strip():
                rest.append(piece.strip())
        slots["company"] = ", ".join(rest) or None
    for box in ("website", "email", "phone"):
        value = slots.get(box)
        kind = _kind(value) if value else None
        if value and kind and kind != box and place(kind, value):
            slots[box] = None
    return Details(
        company=slots["company"], phone=slots["phone"], website=slots["website"],
        email=slots["email"], country=details.country, address=details.address,
        city=details.city, account_id=details.account_id,
    )  # fmt: skip


def find_customers(db: Session, cipher: PiiCipher, details: Details) -> list[Match]:
    """Existing customers (not merged) that match any detail, strongest first."""
    details = route(details)
    country = normalize_country(details.country) if details.country else None
    matches: dict[object, Match] = {}

    def hit(customer: Customer, reason: str) -> None:
        if customer.status == "merged":
            return
        match = matches.setdefault(customer.id, Match(customer))
        if reason == "email_domain" and REASONS["email"] in match.reasons:
            return  # the exact address already says more
        match.add(reason, STRENGTH.get(reason, STRENGTH["name"]))

    live = Customer.status != "merged"

    # The team's own account ID, read from their contact screen or typed as the name.
    ids = [i for i in (details.account_id, details.company) if i and " " not in i.strip()]
    if ids:
        for customer in db.scalars(
            select(Customer).where(
                live, func.lower(Customer.external_ref).in_([i.strip().casefold() for i in ids])
            )
        ):
            hit(customer, "account")

    if details.email:
        email, domain = read_email(details.email)
        if email:
            index = cipher.blind_index("email", email)
            for customer in db.scalars(
                select(Customer).join(CustomerPii).where(CustomerPii.email_bidx == index, live)
            ):
                hit(customer, "email")
            if domain and not is_free_mail(domain):
                for customer in _by_host(db, domain):
                    hit(customer, "email_domain")

    if details.phone:
        indexes = [
            cipher.blind_index("phone", p) for p in phone_candidates(db, details.phone, country)
        ]
        if indexes:
            for customer in db.scalars(
                select(Customer).join(CustomerPii).where(CustomerPii.phone_bidx.in_(indexes), live)
            ):
                hit(customer, "phone")

    host = _host(details.website)
    if host:
        for customer in _by_host(db, host):
            hit(customer, "website")

    if details.address:
        for customer, reason in _by_address(db, cipher, details.address, country):
            hit(customer, reason)

    if details.company:
        for customer, reason in _by_name(db, details.company):
            hit(customer, reason)

    ranked = sorted(
        matches.values(),
        key=lambda m: (-m.score, -(m.customer.priority_score or 0), m.customer.company_name or ""),
    )
    return ranked[:MAX_MATCHES]


def _by_host(db: Session, host: str) -> list[Customer]:
    """Customers on this site: their business domain or confirmed website has the same
    registrable domain (D92: shop.acme.com and acme.com are one business; www. ignored)."""
    site = registrable(host)
    candidates = db.scalars(
        select(Customer).where(
            Customer.status != "merged",
            or_(
                Customer.business_domain == site,
                Customer.business_domain.ilike(f"%.{site}"),
                Customer.resolved_website.ilike(f"%://{site}%"),
                Customer.resolved_website.ilike(f"%.{site}%"),
            ),
        )
    )
    found: list[Customer] = []
    for customer in candidates:
        hosts = [customer.business_domain, _host(customer.resolved_website)]
        if any(h and registrable(h) == site for h in hosts):
            found.append(customer)
    return found


def _house(address: str) -> str | None:
    """The first number in an address that is not the postcode: the street or unit number."""
    match = re.search(r"\b\d+[a-z]?\b", address.casefold())
    return match.group(0) if match else None


def _address_key(address: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", address.casefold()).split())


def _by_address(
    db: Session, cipher: PiiCipher, address: str, country: str | None
) -> list[tuple[Customer, str]]:
    """Customers whose address on file is this one: the same postcode and street number (many
    dealers share a postcode, e.g. New York's 10036), or, with no postcode to read, the same
    address word for word. Addresses are decrypted here, on this server, and never leave it."""
    code = postcode_of(address, country)
    house = _house(address.replace(code, "") if code else address)
    typed = _address_key(address)
    rows = db.execute(
        select(Customer, CustomerPii)
        .join(CustomerPii, CustomerPii.customer_id == Customer.id)
        .where(Customer.status != "merged", CustomerPii.address_enc.is_not(None))
    ).all()
    found: list[tuple[Customer, str]] = []
    for customer, pii in rows:
        stored = read_address(cipher, pii)
        if not stored:
            continue
        if _address_key(stored) == typed:
            found.append((customer, "address"))  # word for word
        elif code:
            theirs = postcode_of(stored, customer.country)
            if theirs == code and house and _house(stored.replace(code, "")) == house:
                found.append(
                    (customer, "building")
                )  # same number and postcode, maybe another suite
    if rows:
        audit.record(db, tenant_id=rows[0][0].tenant_id, user_id=None,
                     action="pii.used_for_matching",
                     details={"purpose": "Ask Culet lookup", "fields": ["address"],
                              "rows": len(rows)})  # fmt: skip
    return found


def _tokens(name: str) -> list[str]:
    words = re.sub(r"[^a-z0-9]+", " ", name.casefold()).split()
    return [w for w in words if len(w) >= 3 and w not in _STOP]


def _word_in(word: str, theirs: list[str]) -> bool:
    """A typed word is one of theirs, allowing a typo in longer words ("jewls", "lamdem")."""
    if word in theirs:
        return True
    return len(word) >= 5 and any(
        len(t) >= 5 and fuzz.ratio(word, t) >= WORD_THRESHOLD for t in theirs
    )


@lru_cache(maxsize=50_000)
def _name_keys(*names: str | None) -> frozenset[str]:
    """Every matching key a name has: the whole name, and its legal and trading names when it
    says "dba" (imports keep "7C Diamonds" as the key of "7C Diamonds Dba Michaels Jewelers").
    Cached: the same customers' names are worked out once, not on every lookup."""
    keys: set[str] = set()
    for name in names:
        if not name:
            continue
        whole = company_key(name)
        if whole:
            keys.add(whole)
        parts = clean_name(name)
        if parts is not None:
            for part in (parts.legal_name, parts.trading_name, parts.search_name):
                k = company_key(part)
                if k and _tokens(k):  # a generic part ("Jewelers Inc") names no one
                    keys.add(k)
    return frozenset(keys)


def _by_name(db: Session, name: str) -> list[tuple[Customer, str]]:
    """Same name (any of its keys: whole, legal, trading), a similar one (typos, word order),
    or every distinctive word of the typed name among theirs, typos allowed. Compared in memory
    against every customer: narrowing in the database first missed names whose only distinctive
    word had a typo (D92)."""
    typed = _name_keys(name)
    if not typed:
        return []
    tokens = _tokens(name)
    rows = db.execute(
        select(
            Customer.id, Customer.company_key, Customer.company_name, Customer.legal_name,
            Customer.trading_name,
        ).where(Customer.status != "merged")
    ).all()  # fmt: skip
    reasons: dict[uuid.UUID, str] = {}
    for cid, ckey, cname, legal, trading in rows:
        theirs: set[str] = set(_name_keys(cname, legal, trading)) | ({ckey} if ckey else set())
        if typed & theirs:
            reasons[cid] = "name"
            continue
        if not tokens:  # only generic words ("Diamonds Inc"): exact matches only
            continue
        best = max((fuzz.token_sort_ratio(a, b) for a in typed for b in theirs), default=0)
        words = sorted({w for n in theirs for w in _tokens(n)})
        if best >= NAME_THRESHOLD:
            reasons[cid] = "similar_name"
        elif all(_word_in(t, words) for t in tokens):
            reasons[cid] = "name_part"
    if not reasons:
        return []
    by_id = {c.id: c for c in db.scalars(select(Customer).where(Customer.id.in_(reasons)))}
    return [(by_id[cid], reason) for cid, reason in reasons.items() if cid in by_id]


def contact_index(cipher: PiiCipher, db: Session, q: str) -> list[str]:
    """Blind indexes for a search box entry that looks like an email or a phone number, so the
    Customers search finds exact contact matches. Empty for anything else."""
    text = q.strip()
    if "@" in text:
        email = read_email(text)[0]
        return [cipher.blind_index("email", email)] if email else []
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 7 and re.fullmatch(r"[\d\s()+.\-]+", text):
        return [cipher.blind_index("phone", p) for p in phone_candidates(db, text, None)]
    return []
