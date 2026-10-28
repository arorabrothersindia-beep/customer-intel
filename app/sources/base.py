"""Source adapter interface (F6, F14): one interface, one adapter per source.

Adapters receive a profile reference (platform, handle, public URL) and nothing else about the
customer (DECISIONS D6). They return normalized profile metadata and posts, keep the raw item
for immutable capture (SI-1), and report what each call cost.
"""

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol, cast

AccountType = Literal["business", "creator", "personal", "unknown"]
ErrorKind = Literal[
    "unavailable", "rate_limited", "quota", "auth", "not_found", "private", "login_required"
]

# Errors where another adapter may succeed; not_found / private / login_required (posts shown
# only to signed-in users) are answers, not failures.
RETRYABLE: frozenset[ErrorKind] = frozenset({"unavailable", "rate_limited", "quota", "auth"})


class SourceError(Exception):
    """A source could not answer. `record` carries the failed call's cost for the ledger."""

    def __init__(self, kind: ErrorKind, message: str, record: "CallRecord | None" = None) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.record = record


@dataclass(frozen=True, slots=True)
class ProfileTarget:
    platform: str
    handle: str
    url: str


@dataclass
class ProfileMeta:
    display_name: str | None = None
    bio: str | None = None
    external_url: str | None = None
    followers: int | None = None
    posts_count: int | None = None
    is_private: bool = False
    account_type: AccountType = "unknown"
    category: str | None = None
    location: str | None = None
    last_post_at: dt.datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict[str, Any])


@dataclass
class Post:
    platform_post_id: str | None
    permalink: str | None
    posted_at: dt.datetime | None
    caption: str | None = None
    hashtags: list[str] = field(default_factory=list[str])
    metrics: dict[str, int] = field(default_factory=dict[str, int])
    media_type: str | None = None
    thumbnail_url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict[str, Any])

    @property
    def complete(self) -> bool:
        """SI-2: items without an id, permalink or timestamp are dropped and logged."""
        return bool(self.platform_post_id and self.permalink and self.posted_at)


@dataclass(frozen=True, slots=True)
class CallRecord:
    """One billable call, written to provider_calls (source of truth for cost)."""

    adapter: str
    operation: Literal["profile", "posts"]
    results: int
    units: int
    cost_inr: Decimal
    latency_ms: int
    status: Literal["ok", "error"]
    error_kind: ErrorKind | None = None


class Adapter(Protocol):
    name: str  # e.g. "youtube_api:1", "provider_primary:apify:1"

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal: ...

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]: ...

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]: ...


def parse_time(value: Any) -> dt.datetime | None:
    """ISO 8601 strings or epoch seconds/milliseconds -> aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, int | float):
        seconds = value / 1000 if value > 10_000_000_000 else value
        return dt.datetime.fromtimestamp(seconds, dt.UTC)
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        if text.isdigit():
            return parse_time(int(text))
        try:
            parsed = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    return None


def as_dict(value: Any) -> dict[str, Any]:
    """JSON object or {} (payloads from providers are untrusted and loosely shaped)."""
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def dicts(value: Any) -> list[dict[str, Any]]:
    return [as_dict(v) for v in as_list(value) if isinstance(v, dict)]


def as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().replace(",", "").isdigit():
        return int(value.strip().replace(",", ""))
    return None
