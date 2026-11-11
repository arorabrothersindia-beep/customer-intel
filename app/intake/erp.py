"""ERP export helpers: names, segments, dates and multi-address email cells.

The ERP export is messy in known ways: numeric account prefixes on names ("1/EXIMCO"), holding
companies trading under another name ("... INC. DBA SIGNATURE 801"), segment labels with trailing
dots and case variants, several email addresses in one cell, and timestamps with microseconds.
"""

import datetime as dt
import re
from dataclasses import dataclass
from typing import Literal

from app.intake.normalize import clean_text, company_key

SegmentKind = Literal["wholesaler", "retailer", "etailer", "overseas", "other"]

_DBA = re.compile(
    r"\s*\b(?:D\s*/?\s*B\s*/?\s*A|DOING\s+BUSINESS\s+AS|T\s*/\s*A|TRADING\s+AS)\b[\s.:,-]*", re.I
)
# "1/EXIMCO": a 1-2 digit account prefix and a slash. "9066 - 3808 ...": a numeric code and a
# dash. A number and a space is part of the name ("47 DDC", "77 DIAMONDS", "651 LIBERTY AVE"),
# as are "1-800-LOOSE" and "3G Co.".
_PREFIX = re.compile(r"^(?:\d{1,2}\s*/\s*|\d+\s+-\s+)")
_SUFFIX = re.compile(
    r"(?<!&)[\s,.]+(?:LLC|L\.L\.C\.?|INC\.?|INCORPORATED|LTD\.?|LIMITED|CORP\.?|CORPORATION|CO\.?|"
    r"COMPANY|LLP|PLC|PVT\.?|PTY\.?|GMBH|S\.?A\.?|LP)$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class CleanName:
    original: str
    legal_name: str  # the registered entity (before any DBA)
    trading_name: str  # the name customers know (after DBA), else the legal name
    search_name: str  # trading name without legal suffixes, for search and matching

    @property
    def key(self) -> str | None:
        return company_key(self.search_name)


def clean_name(name: str) -> CleanName | None:
    original = clean_text(name)
    if original is None:
        return None
    text = _PREFIX.sub("", original).strip(" ,.-/")
    parts = _DBA.split(text, maxsplit=1)
    legal = parts[0].strip(" ,.-") or text
    trading = parts[1].strip(" ,.-") if len(parts) > 1 and parts[1].strip(" ,.-") else legal
    search = trading
    for _ in range(2):  # "FOO CO. LTD"
        search = _SUFFIX.sub("", search).strip(" ,.-")
    return CleanName(original, legal, trading, search or trading)


_SEGMENTS: dict[str, tuple[str, SegmentKind]] = {
    "wholesalers": ("Wholesalers", "wholesaler"),
    "wholesaler": ("Wholesalers", "wholesaler"),
    "out of town wholesalers": ("Out of Town Wholesalers", "wholesaler"),
    "local retailers": ("Local Retailers", "retailer"),
    "out of town retailers": ("Out of Town Retailers", "retailer"),
    "retailers": ("Retailers", "retailer"),
    "etailers": ("Etailers", "etailer"),
    "e-tailers": ("Etailers", "etailer"),
    "online retailers": ("Etailers", "etailer"),
    "overseas": ("Overseas", "overseas"),
}


def normalize_segment(value: str | None) -> tuple[str | None, SegmentKind | None]:
    """'Overseas.' -> ('Overseas', 'overseas'); unknown labels are kept, kind 'other'."""
    text = clean_text(value)
    if text is None:
        return None, None
    key = " ".join(text.rstrip(". ").split()).casefold()
    if key in _SEGMENTS:
        return _SEGMENTS[key]
    return text.rstrip(". "), "other"


# The "T" forms are how Excel datetimes were stored before parse._cell_text wrote them plainly.
_DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%m/%d/%Y %H:%M",
    "%d-%b-%Y",
    "%b %d, %Y",
    "%m/%d/%y",
    "%d-%b-%y",
    "%Y/%m/%d",
)  # fmt: skip  (audit H2: US short forms)


def parse_date(value: str | None) -> dt.date | None:
    text = clean_text(value)
    if text is None:
        return None
    if re.fullmatch(r"\d{5}(?:\.\d+)?", text):  # an Excel serial date that lost its format
        return dt.date(1899, 12, 30) + dt.timedelta(days=int(float(text)))
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


# "..., NY, 10036" / "..., ON, M5V 3L9": a 2-letter state or province just before the postcode.
_REGION = re.compile(
    r",\s*([A-Za-z]{2})\s*,?\s*(?:\d{4,5}(?:-\d{4})?|[A-Za-z]\d[A-Za-z]\s?\d[A-Za-z]\d)[\s,.]*$"
)


def region_of(address: str | None, country: str | None) -> str | None:
    """US state or Canadian province code from a joined address (State is joined before ZIP)."""
    if not address or country not in ("US", "CA") or not (match := _REGION.search(address)):
        return None
    return match.group(1).upper()


def split_emails(value: str | None) -> list[str]:
    """'a@x.com; b@y.com ,a@x.com' -> ['a@x.com', 'b@y.com'] (raw, still to be validated)."""
    text = clean_text(value)
    if text is None:
        return []
    seen: dict[str, None] = {}
    for part in re.split(r"[;,\s]+", text):
        part = part.strip().strip("<>").casefold()
        if part:
            seen.setdefault(part, None)
    return list(seen)
