"""Field normalization (FR-3). Pure functions; no I/O except reading bundled datasets."""

import re
import unicodedata
from urllib.parse import urlsplit

import phonenumbers
import pycountry
from email_validator import EmailNotValidError, validate_email

_PLACEHOLDERS = frozenset({"", "-", "--", "n/a", "na", "nil", "null", "none", "#n/a", "0", "."})

FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "ymail.com",
        "hotmail.com", "hotmail.co.uk", "outlook.com", "outlook.in", "live.com", "msn.com",
        "aol.com", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com",
        "rediffmail.com", "zoho.com", "zohomail.in", "gmx.com", "gmx.net", "mail.com",
        "yandex.com", "btinternet.com", "sky.com", "comcast.net", "verizon.net", "att.net",
    }
)  # fmt: skip

_COUNTRY_ALIASES = {
    "usa": "US", "us": "US", "u.s.": "US", "u.s.a.": "US", "america": "US",
    "united states of america": "US", "uk": "GB", "u.k.": "GB", "england": "GB",
    "scotland": "GB", "wales": "GB", "great britain": "GB", "britain": "GB",
    "uae": "AE", "u.a.e.": "AE", "hong kong": "HK", "south korea": "KR", "korea": "KR",
    "russia": "RU", "vietnam": "VN", "bharat": "IN", "holland": "NL", "the netherlands": "NL",
}  # fmt: skip

_LEGAL_SUFFIXES = frozenset(
    {
        "llc", "l l c", "inc", "incorporated", "ltd", "limited", "pvt", "private", "llp", "plc",
        "corp", "corporation", "co", "company", "gmbh", "ag", "sa", "sarl", "srl", "spa", "bv",
        "nv", "pty", "pte", "oy", "ab", "as", "kk", "lp", "intl", "international",
    }
)  # fmt: skip


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()
    return None if text.casefold() in _PLACEHOLDERS else text


def normalize_country(value: str | None) -> str | None:
    """ISO 3166-1 alpha-2 code, or None if unrecognized."""
    text = clean_text(value)
    if text is None:
        return None
    lowered = text.casefold()
    if lowered in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[lowered]
    for lookup in (
        lambda: pycountry.countries.get(alpha_2=text.upper()) if len(text) == 2 else None,
        lambda: pycountry.countries.get(alpha_3=text.upper()) if len(text) == 3 else None,
        lambda: pycountry.countries.lookup(text),
    ):
        try:
            country = lookup()
        except LookupError:
            country = None
        if country is not None:
            return str(country.alpha_2)
    return None


def normalize_phone(value: str | None, country: str | None) -> tuple[str | None, str | None]:
    """Return (E.164 number, issue code). Issue codes: PHONE_NEEDS_COUNTRY, INVALID_PHONE."""
    text = clean_text(value)
    if text is None:
        return None, None
    # Spreadsheets often store "+44..." as "44..." or prefix "00".
    if text.startswith("00"):
        text = "+" + text[2:]
    if not text.startswith("+") and country is None:
        return None, "PHONE_NEEDS_COUNTRY"
    try:
        number = phonenumbers.parse(text, None if text.startswith("+") else country)
    except phonenumbers.NumberParseException:
        return None, "INVALID_PHONE"
    if not phonenumbers.is_valid_number(number):
        return None, "INVALID_PHONE"
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164), None


def normalize_email(value: str | None) -> tuple[str | None, str | None, str | None]:
    """Return (email, domain, issue code). Lowercased; syntax-checked only, no DNS lookups."""
    text = clean_text(value)
    if text is None:
        return None, None, None
    try:
        result = validate_email(text.casefold(), check_deliverability=False)
    except EmailNotValidError:
        return None, None, "INVALID_EMAIL"
    email = result.normalized.casefold()
    return email, email.rsplit("@", 1)[1], None


def is_free_mail(domain: str | None) -> bool:
    return domain is not None and domain.casefold() in FREE_MAIL_DOMAINS


def normalize_website(value: str | None) -> tuple[str | None, str | None, str | None]:
    """Return (canonical URL, host without www., issue code)."""
    text = clean_text(value)
    if text is None:
        return None, None, None
    if "@" in text and "/" not in text:
        return None, None, "INVALID_WEBSITE"
    candidate = text if re.match(r"^[a-z][a-z0-9+.-]*://", text, re.I) else "https://" + text
    try:
        parts = urlsplit(candidate)
        host = (parts.hostname or "").casefold().rstrip(".")
    except ValueError:
        return None, None, "INVALID_WEBSITE"
    if parts.scheme.casefold() not in {"http", "https"} or not _valid_host(host):
        return None, None, "INVALID_WEBSITE"
    host = host.removeprefix("www.")
    path = parts.path.rstrip("/")
    return f"{parts.scheme.casefold()}://{host}{path}", host, None


def _valid_host(host: str) -> bool:
    labels = host.split(".")
    return (
        len(labels) >= 2
        and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
        and not labels[-1].isdigit()
    )


def company_key(name: str | None) -> str | None:
    """Matching key: accents, punctuation and trailing legal suffixes removed."""
    text = clean_text(name)
    if text is None:
        return None
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    lowered = ascii_text.casefold().replace("&", " and ")
    tokens = re.sub(r"[^a-z0-9]+", " ", lowered).split()
    if tokens and tokens[0] == "the":
        tokens = tokens[1:]
    while len(tokens) > 1 and tokens[-1] in _LEGAL_SUFFIXES:
        tokens.pop()
    key = " ".join(tokens)
    return key or None


def city_key(city: str | None) -> str | None:
    text = clean_text(city)
    if text is None:
        return None
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip() or None
