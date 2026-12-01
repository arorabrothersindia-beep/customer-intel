"""Change detection between research snapshots (D115).

A snapshot keeps what a research pass found in a structured, normalised form: their website,
social profiles and bios, public company contacts, business type, product categories, store
count, price range, Google rating, diamond-sourcing signals, collection launches and a logo
hash. Comparing two snapshots field by field, never the model's wording (which differs on
every run), keeps false alarms out: URLs lose tracking parameters and trailing slashes, text
is compared by its words, numbers by a threshold, and logos by a perceptual hash.

A value that a pass did not find (a site down, a profile not collected) never replaces a good
one: the earlier value is carried forward and marked possibly stale instead of reported as
removed.
"""

import re
from dataclasses import dataclass
from typing import Any, Literal, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

Relevance = Literal["high", "medium", "low"]
Kind = Literal["added", "removed", "changed"]

# Field -> (label, relevance of a change). The order is the order changes are listed in.
FIELDS: dict[str, tuple[str, Relevance]] = {
    "website": ("Website", "high"),
    "contacts": ("Public contact details", "high"),
    "store_count": ("Number of stores", "high"),
    "launches": ("New collections and launches", "high"),
    "categories": ("Product categories", "high"),
    "business_types": ("Type of business", "high"),
    "sourcing": ("Diamond sourcing", "high"),
    "price_range": ("Price range", "medium"),
    "socials": ("Social media profiles", "medium"),
    "bios": ("Social media bios", "medium"),
    "google": ("Google rating and reviews", "medium"),
    "description": ("Business description", "low"),
    "logo": ("Logo", "low"),
    "followers": ("Followers", "low"),
}
# Values a missing source can blank out: kept from the last good snapshot instead.
# The site's own lists only when a pass found none at all; one item fewer is a change (D120).
CARRY = ("website", "contacts", "socials", "bios", "google", "logo", "description",
         "price_range", "store_count", "followers", "categories", "business_types",
         "sourcing")  # fmt: skip

_TRACKING = re.compile(r"^(?:utm_\w+|fbclid|gclid|mc_cid|mc_eid|igshid|ref|ref_src|si)$", re.I)
_WORD = re.compile(r"[a-z0-9]+")
LOGO_DISTANCE = 10  # bits of a 64-bit average hash that may differ before a logo "changed"
RATING_STEP = 0.3
REVIEWS_STEP = 0.2  # a fifth more (or fewer) reviews
FOLLOWERS_STEP = 0.25
PRICE_STEP = 0.25
TEXT_SAME = 0.6  # word overlap at or above this is the same description reworded


@dataclass
class Change:
    field: str
    label: str
    kind: Kind
    relevance: Relevance
    before: Any
    after: Any
    note: str

    def as_dict(self) -> dict[str, Any]:
        return {"field": self.field, "label": self.label, "kind": self.kind,
                "relevance": self.relevance, "before": self.before, "after": self.after,
                "note": self.note}  # fmt: skip


def clean_url(url: str | None) -> str | None:
    """A URL as a person means it: lower-case host without www, no tracking parameters, no
    fragment, no trailing slash, http and https the same."""
    if not url:
        return None
    parts = urlsplit(url.strip() if "://" in url else f"https://{url.strip()}")
    host = (parts.hostname or "").casefold().removeprefix("www.")
    if not host:
        return None
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)])
    path = parts.path.rstrip("/")
    return urlunsplit(("https", host, path, query, ""))


def words(text: str | None) -> set[str]:
    return set(_WORD.findall((text or "").casefold()))


def same_text(a: str | None, b: str | None) -> bool:
    """Reworded is the same: compared by shared words, not characters."""
    wa, wb = words(a), words(b)
    if not wa and not wb:
        return True
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= TEXT_SAME


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def _moved(before: float | None, after: float | None, step: float) -> bool:
    if before is None or after is None:
        return False
    if before == 0:
        return after != 0
    return abs(after - before) / abs(before) >= step


def carry_forward(
    previous: dict[str, Any], current: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """`current` with any blank CARRY field filled from `previous`, and those field names."""
    merged = dict(current)
    stale: list[str] = []
    for key in CARRY:
        if _blank(merged.get(key)) and not _blank(previous.get(key)):
            merged[key] = previous[key]
            stale.append(key)
    # A social profile that was not collected this time keeps its last bio and followers.
    for key in ("bios", "followers"):
        old, new = _dict(previous.get(key)), dict(_dict(merged.get(key)))
        for platform, value in old.items():
            if platform not in new and platform in (_dict(merged.get("socials"))):
                new[platform] = value
                if key not in stale:
                    stale.append(key)
        merged[key] = new
    return merged, stale


def _blank(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def detect(before: dict[str, Any], after: dict[str, Any]) -> list[Change]:
    """Meaningful differences from `before` to `after` (both already carried forward)."""
    out: list[Change] = []

    def add(field: str, kind: Kind, b: Any, a: Any, note: str) -> None:
        label, relevance = FIELDS[field]
        out.append(Change(field, label, kind, relevance, b, a, note))

    # Website.
    wb, wa = clean_url(before.get("website")), clean_url(after.get("website"))
    if wb != wa and (wb or wa):
        add("website", "changed" if wb and wa else "added" if wa else "removed",
            before.get("website"), after.get("website"),
            "Their website address is different" if wb and wa else "")  # fmt: skip

    # Sets of plain values: categories, business types, sourcing, contacts.
    for field in ("categories", "business_types", "sourcing", "contacts"):
        sb = {_norm(x) for x in _list(before.get(field))}
        sa = {_norm(x) for x in _list(after.get(field))}
        new = sorted(x for x in _list(after.get(field)) if _norm(x) not in sb)
        gone = sorted(x for x in _list(before.get(field)) if _norm(x) not in sa)
        if new:
            add(field, "added", None, new, "Now shown: " + ", ".join(new))
        if gone and field != "contacts":
            add(field, "removed", gone, None, "No longer found: " + ", ".join(gone))

    # Social profiles: URLs by platform; bios by words; followers by a threshold.
    sb, sa = _dict(before.get("socials")), _dict(after.get("socials"))
    for platform in sorted(set(sb) | set(sa)):
        ub, ua = clean_url(sb.get(platform)), clean_url(sa.get(platform))
        if ub == ua:
            continue
        kind: Kind = "changed" if ub and ua else "added" if ua else "removed"
        add("socials", kind, sb.get(platform), sa.get(platform), f"{platform.title()} profile")
    bb, ba = _dict(before.get("bios")), _dict(after.get("bios"))
    for platform in sorted(set(bb) & set(ba)):
        if not same_text(bb[platform], ba[platform]):
            add("bios", "changed", bb[platform], ba[platform], f"{platform.title()} bio rewritten")
    fb, fa = _dict(before.get("followers")), _dict(after.get("followers"))
    for platform in sorted(set(fb) & set(fa)):
        if _moved(fb[platform], fa[platform], FOLLOWERS_STEP):
            add("followers", "changed", fb[platform], fa[platform],
                f"{platform.title()} followers {fb[platform]:,} to {fa[platform]:,}")  # fmt: skip

    # New launch posts: by their link, so the same post never counts twice.
    seen = {clean_url(p.get("url")) for p in _list(before.get("launches"))}
    fresh = [p for p in _list(after.get("launches")) if clean_url(p.get("url")) not in seen]
    if fresh:
        add("launches", "added", None, fresh,
            f"{len(fresh)} new launch post{'s' if len(fresh) != 1 else ''}")  # fmt: skip

    # Numbers with thresholds.
    if (
        before.get("store_count")
        and after.get("store_count")
        and (before["store_count"] != after["store_count"])
    ):
        add("store_count", "changed", before["store_count"], after["store_count"],
            f"{before['store_count']} to {after['store_count']} stores")  # fmt: skip
    pb, pa = _dict(before.get("price_range")), _dict(after.get("price_range"))
    if pb and pa and _moved(pb.get("typical"), pa.get("typical"), PRICE_STEP):
        add("price_range", "changed", pb, pa,
            f"Typical price ${pb['typical']:,.0f} to ${pa['typical']:,.0f}")  # fmt: skip
    gb, ga = _dict(before.get("google")), _dict(after.get("google"))
    if gb and ga:
        rating_moved = (gb.get("rating") is not None and ga.get("rating") is not None
                        and abs(ga["rating"] - gb["rating"]) >= RATING_STEP)  # fmt: skip
        if rating_moved or _moved(gb.get("count"), ga.get("count"), REVIEWS_STEP):
            add("google", "changed", gb, ga,
                f"Rating {gb.get('rating')} ({gb.get('count')}) to {ga.get('rating')} "
                f"({ga.get('count')})")  # fmt: skip
    elif ga and not gb:
        add("google", "added", None, ga, "Google listing found")

    # Text and images.
    if (
        before.get("description")
        and after.get("description")
        and not same_text(before["description"], after["description"])
    ):
        add("description", "changed", before["description"], after["description"],
            "Their description says something different")  # fmt: skip
    lb, la = _dict(before.get("logo")), _dict(after.get("logo"))
    if lb.get("hash") and la.get("hash") and hamming(lb["hash"], la["hash"]) > LOGO_DISTANCE:
        add("logo", "changed", lb, la, "Their logo looks different")

    order = list(FIELDS)
    rank = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda c: (rank[c.relevance], order.index(c.field)))


def _dict(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def _norm(value: Any) -> str:
    return " ".join(_WORD.findall(str(value).casefold()))


def headline(changes: list[dict[str, Any]]) -> str:
    """One line for lists: "3 changes (1 high)"."""
    if not changes:
        return "No changes"
    high = sum(1 for c in changes if c.get("relevance") == "high")
    n = len(changes)
    return f"{n} change{'s' if n != 1 else ''}" + (f" ({high} high)" if high else "")
