"""How money and times read for the team: rupees with Indian digit grouping, times in the
team's own time zone (D69). Stored values stay as they are (Decimal rupees, UTC times)."""

import datetime as dt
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
