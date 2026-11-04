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
        # ISP and regional mail (D73): a customer's address there says nothing about a website.
        "optonline.net", "sbcglobal.net", "bellsouth.net", "earthlink.net", "cox.net",
        "charter.net", "roadrunner.com", "rr.com", "twc.com", "frontier.com", "windstream.net",
        "centurylink.net", "embarqmail.com", "juno.com", "netzero.net", "aim.com", "pacbell.net",
        "optimum.net", "snet.net", "prodigy.net", "hotmail.fr", "hotmail.it", "hotmail.es",
        "live.co.uk", "live.ca", "outlook.fr", "yahoo.ca", "yahoo.com.au", "yahoo.fr",
        "yahoo.com.hk", "yahoo.com.sg", "rogers.com", "shaw.ca", "sympatico.ca", "videotron.ca",
        "telus.net", "virginmedia.com", "talktalk.net", "ntlworld.com", "blueyonder.co.uk",
        "bigpond.com", "optusnet.com.au", "xtra.co.nz", "netvigator.com", "singnet.com.sg",
        "qq.com", "163.com", "126.com", "sina.com", "naver.com", "hanmail.net", "web.de",
        "t-online.de", "orange.fr", "free.fr", "wanadoo.fr", "libero.it", "sify.com",
    }
)  # fmt: skip

# Sites that list or mention businesses but are never a business's own website (D73: one list
# for intake, website resolution and search).
LISTING_HOSTS = (
    "facebook.com", "fb.com", "instagram.com", "linkedin.com", "twitter.com", "x.com",
    "youtube.com", "tiktok.com", "pinterest.com", "threads.net", "yelp.com", "yelp.ca",
    "yelp.co.uk", "yelp.com.au", "yellowpages.com", "yellowpages.ca", "yp.com", "bbb.org",
    "mapquest.com", "manta.com", "zoominfo.com", "dnb.com", "bloomberg.com", "crunchbase.com",
    "opencorporates.com", "bizapedia.com", "buzzfile.com", "chamberofcommerce.com",
    "wikipedia.org", "amazon.com", "etsy.com", "ebay.com", "google.com", "goo.gl", "apple.com",
    "foursquare.com", "tripadvisor.com", "glassdoor.com", "indeed.com", "rapaport.com",
    "jewelers.org", "dandb.com", "cylex.us.com", "hotfrog.com", "superpages.com",
    "nextdoor.com", "angi.com", "thumbtack.com", "houzz.com", "alibaba.com", "made-in-china.com",
    "justdial.com", "indiamart.com", "tradeindia.com", "exportersindia.com", "sulekha.com",
    "birdeye.com", "merchantcircle.com", "showmelocal.com", "citysearch.com", "brownbook.net",
    "local.com", "dexknows.com", "loc8nearme.com", "storeboard.com", "trustpilot.com",
    "theknot.com", "weddingwire.com", "zola.com", "opengovus.com", "bizstanding.com",
    "allbiz.com", "whitepages.com", "spokeo.com", "kompass.com", "europages.co.uk",
    "1stdibs.com", "chrono24.com", "wix.com", "wixsite.com", "squareup.com", "linktr.ee",
)  # fmt: skip


def is_listing_host(host: str | None) -> bool:
    """A directory, marketplace or social network: never the company's own website."""
    host = (host or "").casefold().removeprefix("www.")
    return bool(host) and any(host == d or host.endswith("." + d) for d in LISTING_HOSTS)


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
