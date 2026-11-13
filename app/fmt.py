"""How money and times read for the team: rupees with Indian digit grouping, times in the
team's own time zone (D69). Stored values stay as they are (Decimal rupees, UTC times)."""

import datetime as dt
import re
from decimal import Decimal
from functools import lru_cache
from zoneinfo import ZoneInfo

from app.config import get_settings


def inr(value: Decimal | float | int | str | None, places: int = 2) -> str:
    """12345678.5 -> '₹1,23,45,678.50' (lakh and crore grouping); places=0 drops paise."""
    amount = Decimal(str(value or 0))
    sign = "-" if amount < 0 else ""
    whole, _, paise = f"{abs(amount):.{places}f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join([head, *groups, tail] if head else [*groups, tail])
    return f"{sign}₹{whole}" + (f".{paise}" if paise else "")


@lru_cache
def _zone(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def local(value: dt.datetime | None) -> dt.datetime | None:
    """A stored UTC time in the team's time zone (DISPLAY_TIMEZONE, India by default)."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(_zone(get_settings().display_timezone))


# Names typed in capitals (an ERP export's "77 DIAMONDS LTD") read as shouting on screen, and
# capitals are slower to read (D97). On screen only, a name with no lowercase letter is set in
# title case; the stored name, search, exports and the facts keep it exactly as given.
_KEEP_UPPER = frozenset(
    [
        "LLC",
        "LLP",
        "PLC",
        "DBA",
        "USA",
        "US",
        "UK",
        "UAE",
        "NYC",
        "NY",
        "LA",
        "HK",
        "EU",
        "GIA",
        "IGI",
        "II",
        "III",
        "IV",
        "BV",
        "NV",
        "SA",
        "AG",
        "AB",
        "OY",
        "SRL",
        "SPA",
        "JV",
        "LP",
    ]
)
_SUFFIX = {
    s.upper(): s
    for s in ["Inc", "Ltd", "Co", "Corp", "Intl", "Pvt", "GmbH", "Pty", "Ltda", "Bros", "Mfg"]
}
_SMALL = frozenset(
    ["AND", "OF", "THE", "FOR", "AT", "BY", "IN", "ON", "TO", "DE", "DA", "DI", "DU", "LA", "LE"]
)
_APOSTROPHES = "'" + chr(0x2019)  # straight and curly
_VOWELS = set("AEIOUY")


def _word_case(word: str, first: bool) -> str:
    letters = "".join(ch for ch in word if ch.isalpha())
    if not letters:
        return word
    bare = letters.upper()
    if bare in _SUFFIX and len(letters) == len(word.rstrip(".,")):
        return _SUFFIX[bare] + word[len(letters) :]
    if bare in _KEEP_UPPER or any(ch.isdigit() for ch in word):
        return word  # 3G, 21C, DBA: as typed
    if len(bare) <= 4 and not (_VOWELS & set(bare)):
        return word  # DDC, JCB: initials, not a word
    if bare in _SMALL and not first:
        return word.lower()
    out: list[str] = []
    up = True
    for ch in word:
        out.append(ch.upper() if up else ch.lower())
        up = not ch.isalpha() and ch not in _APOSTROPHES  # Michael's, not Michael'S
    return "".join(out)


def greet(text: str | None, contact: object = None) -> str:
    """A pitch line as the rep says it: "[contact]" becomes the contact's first name once it is
    shown, otherwise "there" ("Hello there, ..."), never the bare token (D103)."""
    name = getattr(contact, "contact_name", contact)
    first = name.split()[0] if isinstance(name, str) and name.strip() else "there"
    return (text or "").replace("[contact]", first)


def name_case(name: str | None) -> str:
    """'77 DIAMONDS LTD' -> '77 Diamonds Ltd'; 'Acme Jewels' and '' unchanged."""
    if not name or any(ch.islower() for ch in name):
        return name or ""
    out: list[str] = []
    for i, part in enumerate(name.split(" ")):
        pieces = re.split(r"([-/])", part)  # 1-800-LOOSE, 1/EXIMCO: each piece on its own
        out.append(
            "".join(
                p if p in "-/" else _word_case(p, first=(i == 0 and j == 0))
                for j, p in enumerate(pieces)
            )
        )
    return " ".join(out)
