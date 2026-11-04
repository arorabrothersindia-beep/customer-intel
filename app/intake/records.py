import datetime as dt
from dataclasses import dataclass, field
from typing import Literal

from app.intake.normalize import is_listing_host

CanonicalField = Literal[
    "external_ref",
    "company_name",
    "contact_name",
    "phone",
    "email",
    "address",
    "city",
    "country",
    "website",
    "notes",
    "segment",
    "created_on",
    "last_sale",
    "lead_status",
]

CANONICAL_FIELDS: tuple[CanonicalField, ...] = (
    "external_ref",
    "company_name",
    "contact_name",
    "phone",
    "email",
    "address",
    "city",
    "country",
    "website",
    "notes",
    "segment",
    "created_on",
    "last_sale",
    "lead_status",
)

# Contact fields live only in the encrypted vault; never in customers, logs or third-party calls.
PII_FIELDS: frozenset[CanonicalField] = frozenset({"contact_name", "phone", "email", "address"})

Severity = Literal["blocker", "warning", "info"]


@dataclass(frozen=True, slots=True)
class Issue:
    code: str
    field: CanonicalField | None
    severity: Severity
    suggestion: str


@dataclass(frozen=True, slots=True)
class MappedRow:
    """One input row after column mapping; values are raw text keyed by canonical field."""

    row_number: int
    values: dict[CanonicalField, str]


@dataclass(frozen=True, slots=True)
class RejectedRow:
    row_number: int
    reason: str


@dataclass(slots=True)
class CleanRecord:
    row_number: int
    kind: Literal["company", "individual"]
    external_ref: str | None = None
    company_name: str | None = None
    company_key: str | None = None
    contact_name: str | None = None
    phone_e164: str | None = None
    email: str | None = None
    email_domain: str | None = None
    is_free_mail: bool = False
    address: str | None = None
    city: str | None = None
    region: str | None = None  # state/province: a coarse place like city, not contact data
    country: str | None = None
    website: str | None = None
    website_host: str | None = None
    notes: str | None = None
    emails: list[str] = field(default_factory=list[str])  # every valid address, primary first
    legal_name: str | None = None
    trading_name: str | None = None
    segment: str | None = None
    segment_kind: str | None = None
    lead_status: str | None = None
    created_on: dt.date | None = None
    last_sale_on: dt.date | None = None
    issues: list[Issue] = field(default_factory=list[Issue])

    @property
    def business_domain(self) -> str | None:
        """Domain usable for website resolution: the website host, else a non-free email domain."""
        if self.website_host and not is_listing_host(self.website_host):
            return self.website_host
        # A Facebook page or a Yelp listing in the website column is not a website (D73): the
        # business email's domain, if any, is the better place to start.
        if self.email_domain and not self.is_free_mail:
            return self.email_domain
        return None

    @property
    def is_researchable(self) -> bool:
        return bool(self.company_name or self.business_domain)
