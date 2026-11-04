"""Recognize social profile URLs and reduce them to (platform, handle, canonical URL).

Only profile/page URLs count. Share buttons, posts, videos, login and help pages, and the
platforms' own accounts are ignored. LinkedIn personal profiles (/in/) are recognized so they
can be skipped and logged (FR-9), never analyzed.
"""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, unquote, urlsplit

Platform = Literal["instagram", "facebook", "youtube", "linkedin", "x", "tiktok"]

# Collected in M4 through adapters; the others are stored as links only (PRD: LinkedIn never
# automated; X and TikTok skipped in v1).
# LinkedIn is listed by URL only; X needs the opt-in scraper (a gap otherwise).
COLLECTABLE: frozenset[Platform] = frozenset({"instagram", "facebook", "youtube", "x"})

PLATFORM_NAMES = {
    "youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook", "x": "X",
    "twitter": "X", "linkedin": "LinkedIn", "tiktok": "TikTok", "web": "Web",
}  # fmt: skip


def platform_name(platform: str | None) -> str:
    """How the platform writes its own name: YouTube, LinkedIn, TikTok, X."""
    return PLATFORM_NAMES.get((platform or "").lower(), (platform or "").capitalize())


@dataclass(frozen=True, slots=True)
class ProfileRef:
    platform: Platform
    handle: str  # lowercase; "id:<n>" for numeric Facebook ids, "channel:<id>" for YouTube
    url: str  # canonical https URL
    personal: bool = False  # recognizably a personal account (LinkedIn /in/)


_IG_RESERVED = {
    "p",
    "reel",
    "reels",
    "tv",
    "explore",
    "accounts",
    "stories",
    "about",
    "developer",
    "legal",
    "direct",
    "web",
    "privacy",
    "instagram",
    "share",
}
_FB_RESERVED = {
    "sharer",
    "sharer.php",
    "share",
    "share.php",
    "dialog",
    "plugins",
    "tr",
    "login",
    "login.php",
    "groups",
    "events",
    "watch",
    "photo.php",
    "photo",
    "story.php",
    "permalink.php",
    "hashtag",
    "policies",
    "help",
    "privacy",
    "legal",
    "business",
    "facebook",
    "home.php",
    "marketplace",
    "gaming",
    "notes",
    "media",
    "ads",
    "pg",
    "settings",
    "messages",
    "l.php",
    "v2.0",
    "reel",
    "reels",
    "videos",
}
_X_RESERVED = {
    "intent",
    "share",
    "home",
    "i",
    "search",
    "hashtag",
    "explore",
    "settings",
    "login",
    "signup",
    "tos",
    "privacy",
    "twitter",
    "x",
    "messages",
    "compose",
}
_YT_RESERVED = {
    "watch",
    "embed",
    "shorts",
    "playlist",
    "results",
    "feed",
    "redirect",
    "live",
    "premium",
    "about",
    "t",
    "account",
    "youtube",
}

_IG_HANDLE = re.compile(r"^[a-z0-9._]{1,30}$")
_FB_SLUG = re.compile(r"^[a-z0-9.\-]{3,80}$")
_X_HANDLE = re.compile(r"^[a-z0-9_]{1,15}$")
_YT_HANDLE = re.compile(r"^@[a-z0-9._\-]{3,30}$")
_YT_CHANNEL = re.compile(r"^UC[0-9A-Za-z_\-]{22}$")
_YT_LEGACY = re.compile(r"^[a-z0-9][a-z0-9._\-]{2,50}$")
_LI_SLUG = re.compile(r"^[a-z0-9\-_%.]{2,100}$")
_TT_HANDLE = re.compile(r"^@[a-z0-9._]{2,24}$")


def _host(netloc: str) -> str:
    host = netloc.lower().split("@")[-1].split(":")[0]
    for prefix in ("www.", "m.", "mobile.", "web.", "business.", "en-gb.", "en-us.", "de-de."):
        host = host.removeprefix(prefix)
    return host


def parse_profile(url: str) -> ProfileRef | None:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https", ""):
        return None
    host = _host(parts.netloc)
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if host in ("instagram.com", "instagr.am"):
        return _instagram(segments)
    if host in ("facebook.com", "fb.com", "fb.me"):
        return _facebook(segments, parts.query)
    if host in ("youtube.com",):
        return _youtube(segments)
    if host in ("linkedin.com",) or host.endswith(".linkedin.com"):
        return _linkedin(segments)
    if host in ("x.com", "twitter.com"):
        return _x(segments)
    if host == "tiktok.com":
        return _tiktok(segments)
    return None


def _instagram(segments: list[str]) -> ProfileRef | None:
    if segments and segments[0] == "_u":  # app deep link: instagram.com/_u/handle (D73)
        segments = segments[1:]
    if not segments:
        return None
    handle = segments[0].lower()
    if handle in _IG_RESERVED or not _IG_HANDLE.match(handle):
        return None
    return ProfileRef("instagram", handle, f"https://www.instagram.com/{handle}/")


def _facebook(segments: list[str], query: str) -> ProfileRef | None:
    if not segments:
        return None
    first = segments[0].lower()
    params = parse_qs(query)
    if first == "plugins" and "href" in params:  # page plugin embeds carry the page URL
        inner = parse_profile(params["href"][0])
        return inner if inner and inner.platform == "facebook" else None
    if first == "profile.php" and params.get("id", [""])[0].isdigit():
        page_id = params["id"][0]
        return ProfileRef(
            "facebook", f"id:{page_id}", f"https://www.facebook.com/profile.php?id={page_id}"
        )
    if first == "pg" and len(segments) >= 2:  # old page tabs: facebook.com/pg/<page>/about (D73)
        return _facebook(segments[1:], "")
    if first == "p" and len(segments) >= 2:  # newer pages: facebook.com/p/Name-61550276044764
        tail = segments[1].rsplit("-", 1)[-1]
        if tail.isdigit():
            return ProfileRef("facebook", f"id:{tail}", f"https://www.facebook.com/{tail}")
        return None
    if first in ("pages", "people") and len(segments) >= 3 and segments[-1].isdigit():
        page_id = segments[-1]
        return ProfileRef("facebook", f"id:{page_id}", f"https://www.facebook.com/{page_id}")
    if first in _FB_RESERVED or not _FB_SLUG.match(first):
        return None
    if first.isdigit():
        return ProfileRef("facebook", f"id:{first}", f"https://www.facebook.com/{first}")
    return ProfileRef("facebook", first, f"https://www.facebook.com/{first}")


def _youtube(segments: list[str]) -> ProfileRef | None:
    if not segments:
        return None
    first = segments[0]
    if first.startswith("@") and _YT_HANDLE.match(first.lower()):
        handle = first.lower()
        return ProfileRef("youtube", handle, f"https://www.youtube.com/{handle}")
    if first == "channel" and len(segments) >= 2 and _YT_CHANNEL.match(segments[1]):
        channel = segments[1]
        return ProfileRef(
            "youtube", f"channel:{channel}", f"https://www.youtube.com/channel/{channel}"
        )
    if first in ("c", "user") and len(segments) >= 2 and segments[1].lower() not in _YT_RESERVED:
        name = segments[1].lower()
        return ProfileRef("youtube", f"{first}/{name}", f"https://www.youtube.com/{first}/{name}")
    # A legacy custom address, youtube.com/<name>, is the same channel as youtube.com/c/<name>.
    name = first.lower()
    if len(segments) <= 2 and name not in _YT_RESERVED and _YT_LEGACY.match(name):
        return ProfileRef("youtube", f"c/{name}", f"https://www.youtube.com/c/{name}")
    return None


def _linkedin(segments: list[str]) -> ProfileRef | None:
    if len(segments) < 2:
        return None
    kind, slug = segments[0].lower(), segments[1].lower()
    if not _LI_SLUG.match(slug):
        return None
    if kind in ("company", "school", "showcase"):
        return ProfileRef("linkedin", f"{kind}/{slug}", f"https://www.linkedin.com/{kind}/{slug}/")
    if kind == "in":
        return ProfileRef(
            "linkedin", f"in/{slug}", f"https://www.linkedin.com/in/{slug}/", personal=True
        )
    return None


def _x(segments: list[str]) -> ProfileRef | None:
    if not segments:
        return None
    handle = segments[0].lower().removeprefix("@")
    if handle in _X_RESERVED or not _X_HANDLE.match(handle):
        return None
    return ProfileRef("x", handle, f"https://x.com/{handle}")


def _tiktok(segments: list[str]) -> ProfileRef | None:
    if not segments or not _TT_HANDLE.match(segments[0].lower()):
        return None
    handle = segments[0].lower()
    return ProfileRef("tiktok", handle, f"https://www.tiktok.com/{handle}")
