"""Find customers from whatever a person knows about them (D91).

A typed email or mobile number is normalized exactly as an import would, turned into its blind
index and compared with the vault's index: it is never stored, logged or sent anywhere. The
website and a business email's domain are compared with the customer's domain and confirmed
website; the company name with the matching key, then fuzzily.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import audit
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

# Match strengths: an exact contact or domain match beats any name similarity.
STRENGTH = {"email": 100, "phone": 100, "website": 90, "address": 90, "email_domain": 80,
            "name": 70}  # fmt: skip
REASONS = {
    "email": "Same email",
    "phone": "Same mobile number",
    "website": "Same website",
    "address": "Same address",
    "email_domain": "Email on their website's domain",
    "name": "Same company name",
    "similar_name": "Similar company name",
}
NAME_THRESHOLD = 85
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

    @property
    def empty(self) -> bool:
        return not any((self.company, self.phone, self.website, self.email, self.address))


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
        .limit(6)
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


def find_customers(db: Session, cipher: PiiCipher, details: Details) -> list[Match]:
    """Existing customers (not merged) that match any detail, strongest first."""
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
        for customer in _by_address(db, cipher, details.address, country):
            hit(customer, "address")

    if details.company:
        for customer, reason in _by_name(db, details.company):
            hit(customer, reason)

    ranked = sorted(
        matches.values(),
        key=lambda m: (-m.score, -(m.customer.priority_score or 0), m.customer.company_name or ""),
    )
    return ranked[:MAX_MATCHES]


def _by_host(db: Session, host: str) -> list[Customer]:
    """Customers whose business domain or confirmed website is this host (www. ignored)."""
    pattern = f"%://{host}%"
    pattern_www = f"%://www.{host}%"
    return list(
        db.scalars(
            select(Customer).where(
                Customer.status != "merged",
                or_(
                    Customer.business_domain == host,
                    Customer.resolved_website.ilike(pattern),
                    Customer.resolved_website.ilike(pattern_www),
                ),
            )
        )
    )


def _house(address: str) -> str | None:
    """The first number in an address that is not the postcode: the street or unit number."""
    match = re.search(r"\b\d+[a-z]?\b", address.casefold())
    return match.group(0) if match else None


def _address_key(address: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", address.casefold()).split())


def _by_address(
    db: Session, cipher: PiiCipher, address: str, country: str | None
) -> list[Customer]:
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
    found: list[Customer] = []
    for customer, pii in rows:
        stored = read_address(cipher, pii)
        if not stored:
            continue
        if code:
            theirs = postcode_of(stored, customer.country)
            if theirs == code and house and _house(stored.replace(code, "")) == house:
                found.append(customer)
        elif _address_key(stored) == typed:
            found.append(customer)
    if rows:
        audit.record(db, tenant_id=rows[0][0].tenant_id, user_id=None,
                     action="pii.used_for_matching",
                     details={"purpose": "Ask Culet lookup", "fields": ["address"],
                              "rows": len(rows)})  # fmt: skip
    return found


def _tokens(name: str) -> list[str]:
    words = re.sub(r"[^a-z0-9]+", " ", name.casefold()).split()
    return [w for w in words if len(w) >= 3 and w not in _STOP]


def _by_name(db: Session, name: str) -> list[tuple[Customer, str]]:
    key = company_key(name)
    if not key:
        return []
    found: list[tuple[Customer, str]] = [
        (c, "name") for c in db.scalars(select(Customer).where(Customer.company_key == key))
    ]
    seen = {c.id for c, _ in found}
    tokens = _tokens(name)
    if not tokens:  # only generic words ("Diamonds Inc"): exact matches only
        return found
    candidates = db.scalars(
        select(Customer)
        .where(
            Customer.status != "merged",
            or_(
                *[Customer.company_name.ilike(f"%{t}%") for t in tokens],
                *[Customer.trading_name.ilike(f"%{t}%") for t in tokens],
            ),
        )
        .limit(300)
    )
    for customer in candidates:
        if customer.id in seen:
            continue
        names = [
            n for n in (company_key(customer.company_name), company_key(customer.trading_name)) if n
        ]
        best = max((fuzz.token_sort_ratio(key, n) for n in names), default=0)
        # Part of a longer name ("Loose Diamonds" for "1-800-Loose Diamonds Lamden Jewelry"):
        # every distinctive word typed is one of the customer's words.
        part = any(set(tokens) <= set(_tokens(n)) for n in names)
        if best >= NAME_THRESHOLD or part:
            found.append((customer, "similar_name"))
            seen.add(customer.id)
    return found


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
