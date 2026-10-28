"""Clean a mapped row (FR-3) and score its completeness with fix suggestions (FR-5).

Suggestions never repeat field values: issue rows are stored outside the PII vault.
"""

import datetime as dt
import re

from app.intake.erp import clean_name, normalize_segment, parse_date, region_of, split_emails
from app.intake.normalize import (
    clean_text,
    is_free_mail,
    normalize_country,
    normalize_email,
    normalize_phone,
    normalize_website,
)
from app.intake.records import CanonicalField, CleanRecord, Issue, MappedRow, Severity

_SUGGESTIONS: dict[str, str] = {
    "NOT_RESEARCHABLE": (
        "Add the company name, the website, or a business email address; the record cannot be "
        "researched without one of them."
    ),
    "MISSING_COMPANY": "Add the company name.",
    "FREE_MAIL_NO_WEBSITE": (
        "Email uses a free-mail provider and no website is given; ask the customer for their "
        "website."
    ),
    "MISSING_WEBSITE": "Add the website if known; otherwise it is resolved from the email domain.",
    "INVALID_WEBSITE": "Website is not a valid address; correct it or leave it blank.",
    "INVALID_EMAIL": "Email address is not valid; correct or remove it.",
    "MISSING_EMAIL": "Add a contact email address.",
    "INVALID_PHONE": "Phone number is not valid for the country; check the digits and code.",
    "PHONE_NEEDS_COUNTRY": "Add the country or an international (+) prefix to the phone number.",
    "MISSING_PHONE": "Add a contact phone number.",
    "MISSING_COUNTRY": "Add the country; it is needed to format phone numbers and match locations.",
    "INVALID_COUNTRY": "Country is not recognized; use the country name or ISO code.",
    "MISSING_CITY": "Add the city; it improves duplicate detection and profile matching.",
    "MISSING_CONTACT": "Add the contact person, so the rep knows who to ask for.",
    "MISSING_POSTCODE": (
        "Add the ZIP or postcode; it helps confirm the website and spot duplicates."
    ),
    "INVALID_DATE": "A date could not be read; use YYYY-MM-DD.",
}

_POSTCODE = re.compile(
    r"(?:\b(\d{4,5})(?:-\d{4})?|\b([A-Z]\d[A-Z])\s?(\d[A-Z]\d)|\b([A-Z]{1,2}\d[A-Z\d]?)\s?(\d[A-Z]{2}))"
    r"[\s,.]*$",
    re.I,
)


def postcode_of(address: str | None, country: str | None = None) -> str | None:
    """US ZIP, Canadian or UK postcode at the end of a joined address (ZIP is joined last).
    A 4-digit US ZIP lost its leading zero in Excel ("6443" is 06443)."""
    if not address or not (match := _POSTCODE.search(address)):
        return None
    code = "".join(part for part in match.groups() if part).upper()
    return code.zfill(5) if country == "US" and match.group(1) else code


# Completeness weights, summing to 100.
_WEIGHTS = {
    "company": 25,
    "website": 20,
    "email": 15,
    "phone": 15,
    "country": 15,
    "location": 5,
    "contact": 5,
}
_DOMAIN_ONLY_WEBSITE_CREDIT = 15


def _issue(
    record: CleanRecord, code: str, field: CanonicalField | None, severity: Severity
) -> None:
    record.issues.append(
        Issue(code=code, field=field, severity=severity, suggestion=_SUGGESTIONS[code])
    )


def clean_row(row: MappedRow) -> CleanRecord:
    values = row.values
    company_name = clean_text(values.get("company_name"))
    contact_name = clean_text(values.get("contact_name"))
    name = clean_name(company_name) if company_name else None
    segment, segment_kind = normalize_segment(values.get("segment"))
    record = CleanRecord(
        row_number=row.row_number,
        kind="company" if company_name or not contact_name else "individual",
        external_ref=clean_text(values.get("external_ref")),
        company_name=company_name,
        company_key=name.key if name else None,
        legal_name=name.legal_name if name else None,
        trading_name=name.trading_name if name else None,
        contact_name=contact_name,
        address=clean_text(values.get("address")),
        city=clean_text(values.get("city")),
        notes=clean_text(values.get("notes")),
        segment=segment,
        segment_kind=segment_kind,
        lead_status=clean_text(values.get("lead_status")),
    )
    record.created_on = _date(record, values, "created_on")
    record.last_sale_on = _date(record, values, "last_sale")

    raw_country = clean_text(values.get("country"))
    record.country = normalize_country(raw_country)
    record.region = region_of(record.address, record.country)
    if raw_country is None:
        _issue(record, "MISSING_COUNTRY", "country", "warning")
    elif record.country is None:
        _issue(record, "INVALID_COUNTRY", "country", "warning")

    _clean_emails(record, values.get("email"))

    phone, phone_issue = normalize_phone(values.get("phone"), record.country)
    record.phone_e164 = phone
    if phone_issue:
        _issue(record, phone_issue, "phone", "warning")
    elif clean_text(values.get("phone")) is None:
        _issue(record, "MISSING_PHONE", "phone", "info")

    website, host, website_issue = normalize_website(values.get("website"))
    record.website, record.website_host = website, host
    if website_issue:
        _issue(record, website_issue, "website", "warning")

    if not record.is_researchable:
        _issue(record, "NOT_RESEARCHABLE", None, "blocker")
    if company_name is None and record.kind == "company":
        _issue(record, "MISSING_COMPANY", "company_name", "warning")
    if website is None and website_issue is None:
        if record.is_free_mail:
            _issue(record, "FREE_MAIL_NO_WEBSITE", "website", "warning")
        elif record.business_domain is None:
            _issue(record, "MISSING_WEBSITE", "website", "info")
    if record.city is None and record.address is None:
        _issue(record, "MISSING_CITY", "city", "info")
    if record.kind == "company" and contact_name is None:
        _issue(record, "MISSING_CONTACT", "contact_name", "info")
    if (
        record.address
        and record.country in {"US", "CA", "GB"}
        and not postcode_of(record.address, record.country)
    ):
        _issue(record, "MISSING_POSTCODE", "address", "info")
    return record


def _date(
    record: CleanRecord, values: dict[CanonicalField, str], field: CanonicalField
) -> dt.date | None:
    raw = clean_text(values.get(field))
    parsed = parse_date(raw)
    if raw is not None and parsed is None:
        _issue(record, "INVALID_DATE", field, "info")
    return parsed


def _clean_emails(record: CleanRecord, raw: str | None) -> None:
    """Keep every valid address; the first business address is primary (its domain finds the
    website), else the first personal one. One bad address in a cell does not drop the others."""
    valid: list[tuple[str, str]] = []
    invalid = False
    for part in split_emails(raw):
        email, domain, issue = normalize_email(part)
        if email and domain:
            valid.append((email, domain))
        invalid |= issue is not None
    business = [pair for pair in valid if not is_free_mail(pair[1])]
    ordered = business + [pair for pair in valid if pair not in business]
    record.emails = [email for email, _ in ordered]
    if ordered:
        record.email, record.email_domain = ordered[0]
        record.is_free_mail = not business
    if invalid:
        _issue(record, "INVALID_EMAIL", "email", "warning")
    elif not ordered:
        _issue(record, "MISSING_EMAIL", "email", "info")


def quality_score(record: CleanRecord) -> int:
    score = 0
    if record.company_name:
        score += _WEIGHTS["company"]
    if record.website:
        score += _WEIGHTS["website"]
    elif record.business_domain:
        score += _DOMAIN_ONLY_WEBSITE_CREDIT
    if record.email:
        score += _WEIGHTS["email"]
    if record.phone_e164:
        score += _WEIGHTS["phone"]
    if record.country:
        score += _WEIGHTS["country"]
    if record.city or record.address:
        score += _WEIGHTS["location"]
    if record.contact_name:
        score += _WEIGHTS["contact"]
    return score
