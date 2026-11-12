"""A customer's local time from their location, so a rep in India knows whether it is a good
moment to call a jeweller in Los Angeles (D71).

The zone comes from the state or province (US, Canada) or the country. A US customer without a
state has no single zone, so no time is shown rather than a guess.
"""

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from app.fmt import local

_EAST = ("CT", "DE", "DC", "FL", "GA", "IN", "KY", "ME", "MD", "MA", "MI", "NH", "NJ", "NY", "NC",
         "OH", "PA", "RI", "SC", "VT", "VA", "WV")  # fmt: skip
_CENTRAL = ("AL", "AR", "IL", "IA", "KS", "LA", "MN", "MS", "MO", "NE", "ND", "OK", "SD", "TN",
            "TX", "WI")  # fmt: skip
_MOUNTAIN = ("CO", "ID", "MT", "NM", "UT", "WY")
_PACIFIC = ("CA", "NV", "OR", "WA")
_US = {
    **dict.fromkeys(_EAST, "America/New_York"), **dict.fromkeys(_CENTRAL, "America/Chicago"),
    **dict.fromkeys(_MOUNTAIN, "America/Denver"), **dict.fromkeys(_PACIFIC, "America/Los_Angeles"),
    "AZ": "America/Phoenix", "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
    "PR": "America/Puerto_Rico",
}  # fmt: skip
_CA = {
    "BC": "America/Vancouver", "AB": "America/Edmonton", "SK": "America/Regina",
    "MB": "America/Winnipeg", "ON": "America/Toronto", "QC": "America/Toronto",
    "NB": "America/Halifax", "NS": "America/Halifax", "PE": "America/Halifax",
    "NL": "America/St_Johns",
}  # fmt: skip
_COUNTRY = {
    "GB": "Europe/London", "IE": "Europe/Dublin", "IN": "Asia/Kolkata", "AE": "Asia/Dubai",
    "HK": "Asia/Hong_Kong", "SG": "Asia/Singapore", "TH": "Asia/Bangkok", "CN": "Asia/Shanghai",
    "JP": "Asia/Tokyo", "IL": "Asia/Jerusalem", "BE": "Europe/Brussels", "NL": "Europe/Amsterdam",
    "DE": "Europe/Berlin", "FR": "Europe/Paris", "IT": "Europe/Rome", "ES": "Europe/Madrid",
    "CH": "Europe/Zurich", "AT": "Europe/Vienna",
    "NZ": "Pacific/Auckland", "ZA": "Africa/Johannesburg", "CY": "Asia/Nicosia",
    # Overseas buyers' countries with one time zone (audit L9).
    "SA": "Asia/Riyadh", "KW": "Asia/Kuwait", "QA": "Asia/Qatar", "BH": "Asia/Bahrain",
    "OM": "Asia/Muscat", "TR": "Europe/Istanbul", "KR": "Asia/Seoul", "TW": "Asia/Taipei",
    "MY": "Asia/Kuala_Lumpur", "PH": "Asia/Manila", "VN": "Asia/Ho_Chi_Minh",
    "LK": "Asia/Colombo", "BD": "Asia/Dhaka", "PK": "Asia/Karachi", "NP": "Asia/Kathmandu",
    "LB": "Asia/Beirut", "JO": "Asia/Amman", "EG": "Africa/Cairo", "KE": "Africa/Nairobi",
    "NG": "Africa/Lagos", "SE": "Europe/Stockholm", "DK": "Europe/Copenhagen",
    "NO": "Europe/Oslo", "FI": "Europe/Helsinki", "PL": "Europe/Warsaw", "PT": "Europe/Lisbon",
    "GR": "Europe/Athens", "CZ": "Europe/Prague", "HU": "Europe/Budapest",
    "LU": "Europe/Luxembourg", "MC": "Europe/Monaco",
}  # fmt: skip
# Several zones: a time only with the region (Sydney is not Perth, Toronto not Vancouver).
_AU = {
    "NSW": "Australia/Sydney", "VIC": "Australia/Melbourne", "QLD": "Australia/Brisbane",
    "SA": "Australia/Adelaide", "WA": "Australia/Perth", "TAS": "Australia/Hobart",
    "ACT": "Australia/Sydney", "NT": "Australia/Darwin",
}  # fmt: skip
OPEN_HOUR, CLOSE_HOUR = 9, 18  # business hours, Monday to Friday


@dataclass(frozen=True)
class LocalTime:
    when: dt.datetime
    place: str  # the city or country the time is for

    @property
    def clock(self) -> str:
        """'9:40 am'."""
        return clock(self.when)

    @property
    def opens_at(self) -> dt.datetime:
        """When business hours next start there (now, while they are open)."""
        if self.open_now:
            return self.when
        day = self.when.replace(hour=OPEN_HOUR, minute=0, second=0, microsecond=0)
        if self.when.hour >= OPEN_HOUR:
            day += dt.timedelta(days=1)
        while day.weekday() >= 5:
            day += dt.timedelta(days=1)
        return day

    @property
    def open_now(self) -> bool:
        return self.when.weekday() < 5 and OPEN_HOUR <= self.when.hour < CLOSE_HOUR

    @property
    def day_note(self) -> str:
        """'' on a weekday, else 'Saturday' or 'Sunday'."""
        return "" if self.when.weekday() < 5 else self.when.strftime("%A")


def clock(when: dt.datetime) -> str:
    """'9:40 am', '12:05 pm' (portable: no %-I on Windows)."""
    hour = when.hour % 12 or 12
    return f"{hour}:{when:%M} {'am' if when.hour < 12 else 'pm'}"


def open_pairs(pairs: Iterable[tuple[str | None, str | None]], now: dt.datetime | None = None
               ) -> list[tuple[str | None, str | None]]:  # fmt: skip
    """The (country, region) pairs whose customers are inside business hours right now."""
    now = now or dt.datetime.now(dt.UTC)
    found: list[tuple[str | None, str | None]] = []
    for country, region in pairs:
        zone = zone_for(country, region)
        if zone is None:
            continue
        here = now.astimezone(ZoneInfo(zone))
        if here.weekday() < 5 and OPEN_HOUR <= here.hour < CLOSE_HOUR:
            found.append((country, region))
    return found


def zone_for(country: str | None, region: str | None) -> str | None:
    country = (country or "").upper()
    region = (region or "").upper()
    if country in ("US", "") and region in _US:
        return _US[region]
    if country == "CA" and region in _CA:
        return _CA[region]
    if country == "AU" and region in _AU:
        return _AU[region]
    if country in ("US", "CA", "AU", "MX", "BR", "RU", "ID", "AR"):
        return None  # several zones; better nothing than a wrong time (audit L9)
    return _COUNTRY.get(country)


def opens_for_team(lt: LocalTime) -> str:
    """When a closed customer opens, in the team's time: '7:30 pm your time', or with the day
    ('Mon 7:30 pm your time') when that is not today for the team."""
    team = local(lt.opens_at) or lt.opens_at
    now = local(lt.when) or lt.when
    day = "" if team.date() == now.date() else team.strftime("%a ")
    return f"{day}{clock(team)} your time"


def local_time(customer: Any, now: dt.datetime | None = None) -> LocalTime | None:
    zone = zone_for(customer.country, getattr(customer, "region", None))
    if zone is None:
        return None
    now = now or dt.datetime.now(dt.UTC)
    city = " ".join(w.capitalize() for w in (customer.city or "").split())
    return LocalTime(when=now.astimezone(ZoneInfo(zone)), place=city or customer.country or "")
