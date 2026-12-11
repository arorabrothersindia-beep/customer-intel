"""What their own posts show (D109): how active they are, which products they post about most,
recent launches, the posts their followers engage with, and how interested they look in
lab-grown, natural and coloured diamonds and custom jewellery.

Counted in code from the posts Culet stored (captions, hashtags, and what the image reader
saw), with the same word rules as the website facts, so every number points at posts. Only
the public business accounts a lead accepted count; a personal profile never does.
"""

import datetime as dt
import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Claim, Evidence, SocialAccount, SocialPost
from app.research.analyze import engagement
from app.research.jewelry import JewelryProfile, post_topics
from app.research.post_items import SHAPES, PostItems, count_items, items_in
from app.social.urls import platform_name

_SHAPE_RES = [(label, re.compile(p, re.I)) for label, p in SHAPES]
RECENT_POSTS = 30  # the newest posts across their accounts that the mix and interest read
ACTIVE_DAYS = 30
SLOWING_DAYS = 120
LAUNCH_DAYS = 120
EXCERPT_CHARS = 140

Level = Literal["strong", "some", "none"]
Activity = Literal["active", "slowing", "dormant"]

# What a jeweller posts about, in the order a tie is shown.
MIX_TOPICS: dict[str, str] = {
    "bridal": "Bridal",
    "lab_grown": "Lab-grown",
    "natural_diamonds": "Natural diamonds",
    "coloured": "Coloured diamonds",
    "fancy": "Fancy shapes",
    "custom": "Custom work",
    "melee": "Tennis and eternity",
    "simulants": "Moissanite",
    "gemstones": "Gemstones",
    "loose_diamonds": "Loose diamonds",
    "watches": "Watches",
}
# The interests the brief asks about: (key, label, jewellery-profile bucket and post topic).
INTERESTS: tuple[tuple[str, str, str], ...] = (
    ("lab_grown", "Lab-grown diamonds", "lab_grown"),
    ("natural", "Natural diamonds", "natural_diamonds"),
    ("coloured", "Coloured diamonds", "coloured"),
    ("custom", "Custom jewellery", "custom"),
)
LEVEL_LABELS: dict[Level, str] = {"strong": "Strong", "some": "Some", "none": "None found"}

_LAUNCH = re.compile(
    r"\bnew (?:collection|arrivals?|line|drop|designs?|pieces?)\b|\bintroducing\b|"
    r"\bjust (?:dropped|launched|arrived|landed)\b|\blaunch(?:ed|es|ing)?\b|\bnow available\b|"
    r"\bmeet (?:the|our) new\b|\bunveil(?:ed|s|ing)?\b",
    re.I,
)


_INSTAGRAM = re.compile(r"^https?://(?:www\.)?instagram\.com/(p|reel|tv)/([\w-]+)", re.I)
_YOUTUBE = re.compile(
    r"^https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?v=|shorts/|embed/)|youtu\.be/)"
    r"([\w-]{6,})",
    re.I,
)


def embed_url(url: str) -> str | None:
    """The platform's own embed player for a post (D118): Instagram's, or YouTube's
    privacy-enhanced one. Nothing is downloaded or stored by Culet; other platforms: None."""
    if m := _INSTAGRAM.match(url):
        return f"https://www.instagram.com/{m.group(1).lower()}/{m.group(2)}/embed/"
    if m := _YOUTUBE.match(url):
        return f"https://www.youtube-nocookie.com/embed/{m.group(1)}"
    return None


@dataclass
class PostRef:
    url: str
    day: dt.date
    at: dt.datetime  # shown through the |day filter, in the same time zone as the table
    platform: str
    excerpt: str
    engagement: int = 0
    topics: list[str] = field(default_factory=list[str])  # MIX_TOPICS labels

    @property
    def embed(self) -> str | None:
        return embed_url(self.url)


@dataclass
class Picture:
    """One of their posts shown in the Social Media block (D138), through the platform's own
    player: what it shows, read from the caption or by the image reader, and the pieces in it."""

    url: str
    at: dt.datetime
    platform: str
    shows: str  # what the post shows, in one sentence
    engagement: int = 0
    items: list[str] = field(default_factory=list[str])  # post_items keys
    shapes: list[str] = field(default_factory=list[str])  # SHAPES labels

    @property
    def embed(self) -> str | None:
        return embed_url(self.url)


PICTURES = 5
_TAG_OR_EMOJI = re.compile(r"#\w+|@\w+|[🀀-🫿☀-➿️‍]")


def _shows(caption: str, seen: str) -> str:
    """What a post shows in a sentence or two: the image reader's words, else the caption's
    opening, long enough to say something ("Fair trade." alone does not)."""
    for read_in_picture, text in ((True, seen), (False, caption)):
        text = " ".join(_TAG_OR_EMOJI.sub(" ", text).split()).strip(" -|.")
        if len(text) < 12:
            continue
        first = ""
        for part in re.split(r"(?<=[.!?])\s+", text):
            first = f"{first} {part}".strip()
            if len(first) >= 40:
                break
        if len(first) < 25 and not read_in_picture:
            return ""  # "They last longer too." says nothing a rep can use
        if len(first) > 150:
            first = first[:150].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
        return first if first.endswith((".", "!", "?", "…")) else f"{first}."
    return ""


def pick_pictures(found: list[Picture], n: int = PICTURES) -> list[Picture]:
    """Up to n posts a rep can use: ones showing pieces we supply first, a different piece each
    where possible, then the best liked; ones the page can show before ones it can only link."""
    useful = [p for p in found if p.shows]
    ranked = sorted(useful, key=lambda p: (not any(k != "watches" for k in p.items),
                                           p.embed is None, -p.engagement))  # fmt: skip
    out: list[Picture] = []
    leads: set[str] = set()
    for p in ranked:
        lead = p.items[0] if p.items else ""
        if lead and lead in leads:
            continue
        leads.add(lead)
        out.append(p)
        if len(out) == n:
            return out
    out += [p for p in ranked if p not in out][: n - len(out)]
    return out


@dataclass
class Interest:
    key: str
    label: str
    level: Level
    facts: int  # checked facts (website pages and posts) in the jewellery view
    posts: int  # of the recent posts read
    fact_quote: str | None = None
    fact_url: str | None = None
    post_urls: list[str] = field(default_factory=list[str])

    @property
    def level_label(self) -> str:
        return LEVEL_LABELS[self.level]


@dataclass
class SocialSignals:
    posts_read: int = 0  # recent posts the mix and interest rest on
    platforms: list[str] = field(default_factory=list[str])  # names, e.g. "Instagram"
    activity: Activity | None = None
    last_post: dt.date | None = None
    last_post_at: dt.datetime | None = None
    posts_90_days: int = 0
    # (label, posts, percent)
    mix: list[tuple[str, int, int]] = field(default_factory=list[tuple[str, int, int]])
    launches: list[PostRef] = field(default_factory=list[PostRef])
    top_posts: list[PostRef] = field(default_factory=list[PostRef])
    interest: list[Interest] = field(default_factory=list[Interest])
    pieces: PostItems = field(default_factory=PostItems)  # item by item (D130)
    pictures: list[Picture] = field(default_factory=list[Picture])  # 4 or 5 to show (D138)

    @property
    def activity_label(self) -> str | None:
        return {"active": "Active", "slowing": "Slowing down", "dormant": "Quiet"}.get(
            self.activity or ""
        )

    def hints(self) -> str:
        """The signals as plain lines for the pitch prompt: hints, not facts."""
        lines: list[str] = []
        if self.activity and self.last_post:
            lines.append(
                f"Posting: {self.activity} ({self.posts_90_days} posts in the last 90 days on "
                f"{', '.join(self.platforms)}; last post {self.last_post:%Y-%m-%d})."
            )
        if self.mix:
            parts = ", ".join(f"{label.lower()} {n} of {self.posts_read}" for label, n, _ in
                              self.mix[:5])  # fmt: skip
            lines.append(f"What their recent posts show most: {parts}.")
        if self.interest:
            parts = "; ".join(
                f"{i.label.lower()} {i.level_label.lower()} ({i.facts} checked facts, "
                f"{i.posts} of {self.posts_read} recent posts)"
                for i in self.interest
            )
            lines.append(f"Interest: {parts}.")
        for post in self.launches[:2]:
            lines.append(f'Recent launch post {post.day:%Y-%m-%d}: "{post.excerpt[:100]}"')
        return "\n".join(lines)


def social_signals(
    db: Session,
    customer_id: uuid.UUID,
    run_id: uuid.UUID | None,
    jewelry: JewelryProfile | None,
    today: dt.date,
) -> SocialSignals:
    rows = db.execute(
        select(SocialPost, SocialAccount.platform)
        .join(SocialAccount, SocialAccount.id == SocialPost.account_id)
        .where(
            SocialAccount.customer_id == customer_id,
            SocialAccount.status == "accepted",
            SocialAccount.account_type != "personal",
            SocialPost.removed_at.is_(None),
        )
        .order_by(SocialPost.posted_at.desc())
        .limit(300)
    ).all()
    seen = _image_descriptions(db, run_id)
    out = SocialSignals()
    recent: list[PostRef] = []
    tagged: list[set[str]] = []
    read: list[tuple[str, str, int, str]] = []  # (text, url, reactions, platform): items
    found: list[Picture] = []
    for post, platform in rows:
        day = post.posted_at.date()
        if (today - day).days <= 90:
            out.posts_90_days += 1
        name = platform_name(platform)
        if name not in out.platforms:
            out.platforms.append(name)
        if len(recent) >= RECENT_POSTS:
            continue
        caption = " ".join((post.caption_excerpt or "").split())
        topics = post_topics(f"{caption} {seen.get(post.id, '')}", post.hashtags or [])
        tags = " ".join(t.lstrip("#") for t in post.hashtags or [])
        read.append((f"{caption} {tags} {seen.get(post.id, '')}", post.permalink,
                     engagement(post.metrics or {}), platform))  # fmt: skip
        recent.append(PostRef(
            url=post.permalink, day=day, at=post.posted_at, platform=name,
            excerpt=caption[:EXCERPT_CHARS],
            engagement=engagement(post.metrics or {}),
            topics=[label for key, label in MIX_TOPICS.items() if key in topics],
        ))  # fmt: skip
        tagged.append(topics)
        text = read[-1][0]
        found.append(Picture(
            url=post.permalink, at=post.posted_at, platform=name,
            shows=_shows(caption, seen.get(post.id, "")),
            engagement=engagement(post.metrics or {}), items=items_in(text),
            shapes=[label for label, pattern in _SHAPE_RES if pattern.search(text)],
        ))  # fmt: skip
    if not rows:
        out.interest = _interest(jewelry, [], [], 0)
        return out
    out.posts_read = len(recent)
    out.pieces = count_items(read)
    out.pictures = pick_pictures(found)
    out.last_post_at = rows[0][0].posted_at
    out.last_post = out.last_post_at.date()
    age = (today - out.last_post).days
    out.activity = (
        "active" if age <= ACTIVE_DAYS else "slowing" if age <= SLOWING_DAYS else "dormant"
    )
    counts = [(label, sum(key in t for t in tagged)) for key, label in MIX_TOPICS.items()]
    out.mix = sorted(
        ((label, n, round(100 * n / len(recent))) for label, n in counts if n),
        key=lambda item: -item[1],
    )
    out.launches = [
        p for p in recent if (today - p.day).days <= LAUNCH_DAYS and _LAUNCH.search(p.excerpt)
    ][:4]
    out.top_posts = sorted((p for p in recent if p.engagement > 0), key=lambda p: -p.engagement)[:3]
    out.interest = _interest(jewelry, recent, tagged, len(recent))
    return out


def _interest(
    jewelry: JewelryProfile | None, recent: list[PostRef], tagged: list[set[str]], read: int
) -> list[Interest]:
    """Strong: checked facts and at least two posts, three facts, or many posts (three, or a
    fifth of those read, whichever is more). Some: any of it. None found: nothing, which says
    only that nothing was found on their channels, never that they are not interested."""
    found: list[Interest] = []
    many = max(3, math.ceil(read * 0.2))
    for key, label, topic in INTERESTS:
        facts = list(getattr(jewelry, topic)) if jewelry is not None else []
        posts = [p.url for p, t in zip(recent, tagged, strict=True) if topic in t]
        if (facts and len(posts) >= 2) or len(facts) >= 3 or len(posts) >= many:
            level: Level = "strong"
        elif facts or posts:
            level = "some"
        else:
            level = "none"
        first = facts[0] if facts else None
        found.append(Interest(
            key=key, label=label, level=level, facts=len(facts), posts=len(posts),
            fact_quote=first.snippet if first else None,
            fact_url=first.source_url if first else None, post_urls=posts[:3],
        ))  # fmt: skip
    return found


def _image_descriptions(db: Session, run_id: uuid.UUID | None) -> dict[uuid.UUID, str]:
    """What the image reader saw in each post this run, so a ring in a photo with a caption
    of only emojis still counts."""
    if run_id is None:
        return {}
    rows = db.execute(
        select(Evidence.post_id, Evidence.image_description)
        .join(Claim, Claim.id == Evidence.claim_id)
        .where(
            Claim.run_id == run_id,
            Evidence.post_id.is_not(None),
            Evidence.image_description.is_not(None),
        )
    ).all()
    found: dict[uuid.UUID, str] = {}
    for post_id, description in rows:
        if post_id is not None and description:
            found[post_id] = f"{found.get(post_id, '')} {description}".strip()
    return found
