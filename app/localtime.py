"""A customer's local time from their location, so a rep in India knows whether it is a good
moment to call a jeweller in Los Angeles (D71).

The zone comes from the state or province (US, Canada) or the country. A US customer without a
state has no single zone, so no time is shown rather than a guess.
"""

import datetime as dt
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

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
    "CH": "Europe/Zurich", "AT": "Europe/Vienna", "AU": "Australia/Sydney",
    "NZ": "Pacific/Auckland", "ZA": "Africa/Johannesburg", "MX": "America/Mexico_City",
    "CA": "America/Toronto", "CY": "Asia/Nicosia",
}  # fmt: skip
OPEN_HOUR, CLOSE_HOUR = 9, 18  # business hours, Monday to Friday


@dataclass(frozen=True)
class LocalTime:
    when: dt.datetime
    place: str  # the city or country the time is for

    @property
    def clock(self) -> str:
        """'9:40 am'."""
        hour = self.when.hour % 12 or 12
        return f"{hour}:{self.when:%M} {'am' if self.when.hour < 12 else 'pm'}"

    @property
    def open_now(self) -> bool:
        return self.when.weekday() < 5 and OPEN_HOUR <= self.when.hour < CLOSE_HOUR

    @property
    def day_note(self) -> str:
        """'' on a weekday, else 'Saturday' or 'Sunday'."""
        return "" if self.when.weekday() < 5 else self.when.strftime("%A")


def zone_for(country: str | None, region: str | None) -> str | None:
    country = (country or "").upper()
    region = (region or "").upper()
    if country in ("US", "") and region in _US:
        return _US[region]
    if country == "CA" and region in _CA:
        return _CA[region]
    if country == "US":
        return None  # several zones; better nothing than a wrong time
    return _COUNTRY.get(country)


def local_time(customer: Any, now: dt.datetime | None = None) -> LocalTime | None:
    zone = zone_for(customer.country, getattr(customer, "region", None))
    if zone is None:
        return None
    now = now or dt.datetime.now(dt.UTC)
    city = " ".join(w.capitalize() for w in (customer.city or "").split())
    return LocalTime(when=now.astimezone(ZoneInfo(zone)), place=city or customer.country or "")
