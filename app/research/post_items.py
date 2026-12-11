"""Which pieces a jeweller posts about, item by item (D130): stud earrings, tennis necklaces,
engagement rings, and the shapes and stones in them, counted from their own posts, with the item
their followers answer to most. A rep wants "most of their posts are studs", not a follower count.

Counted in code from the caption, the hashtags and what the image reader saw, so every number
points at posts. Likes and comments are compared between their own items only, never shown.
"""

import re
from dataclasses import dataclass, field

# (key, label, pattern). A post can show several; a broad item (rings, earrings, necklaces,
# bracelets) counts only when no narrower one of its kind matched the same post.
ITEMS: tuple[tuple[str, str, str], ...] = (
    ("engagement", "Engagement rings",
     r"\bengagement\b|\bpropos(?:al|e|ed|ing)\b|\bengaged\b|\bsolitaire rings?\b|\bhalo rings?\b|"
     r"engagementrings?|\bbridal\b"),
    ("bands", "Wedding and eternity bands",
     r"\b(?:wedding|eternity|anniversary|stacking) (?:band|ring)s?\b|weddingbands?|"
     r"eternityrings?|\bbands?\b"),
    ("studs", "Stud earrings", r"\bstuds?\b|\bstud earrings?\b|studearrings|diamondstuds"),
    ("tennis_necklace", "Tennis necklaces",
     r"\btennis necklaces?\b|\briviera\b|tennisnecklace"),
    ("tennis_bracelet", "Tennis bracelets", r"\btennis bracelets?\b|tennisbracelet"),
    ("pendants", "Pendants and necklaces",
     r"\bpendants?\b|\bnecklaces?\b|\blariats?\b|\bchains?\b|diamondnecklace"),
    ("earrings", "Earrings (drops and hoops)",
     r"\bearrings?\b|\bhoops?\b|\bhuggies\b|\bdrops?\b(?= earrings?)"),
    ("bracelets", "Bracelets and bangles", r"\bbracelets?\b|\bbangles?\b|\bcuffs?\b"),
    ("rings", "Fashion rings", r"\brings?\b|\bsignet\b"),
    ("watches", "Watches",
     r"\bwatch(?:es)?\b|\btimepieces?\b|\brolex\b|\bpatek\b|\bomega\b|\bbreitling\b|\btudor\b|"
     r"\bdials?\b"),
    ("loose", "Loose diamonds", r"\bloose (?:lab[- ]grown |natural )?(?:diamond|stone)s?\b"),
)  # fmt: skip
# A broad item and the narrower ones that already say it.
_NARROWER = {
    "rings": ("engagement", "bands"),
    "earrings": ("studs",),
    "pendants": ("tennis_necklace",),
    "bracelets": ("tennis_bracelet",),
}
SHAPES: tuple[tuple[str, str], ...] = (
    ("Oval", r"\bovals?\b"),
    ("Pear", r"\bpears?\b(?![- ]?(?:tree|shaped body))"),
    ("Emerald cut", r"\bemerald[- ]?cut\b|\bemeraldcut"),
    ("Cushion", r"\bcushions?\b(?! cover)"),
    ("Marquise", r"\bmarquise\b"),
    ("Asscher", r"\basscher\b"),
    ("Princess", r"\bprincess[- ]cut\b"),
    ("Radiant", r"\bradiant[- ]cut\b|\bradiant (?:diamond|ring)"),
    ("Heart", r"\bheart[- ]shaped?\b|\bheart diamonds?\b"),
    ("Coloured diamonds",
     r"\b(?:pink|yellow|blue|green|canary|champagne|fancy[- ]colou?red?) (?:lab )?diamonds?\b"),
    ("Coloured gemstones",
     r"\bsapphires?\b|\brub(?:y|ies)\b|\btanzanite\b|\bemeralds?\b(?![- ]?cut)"),
)  # fmt: skip

_ITEMS = [(k, label, re.compile(p, re.I)) for k, label, p in ITEMS]
_SHAPES = [(label, re.compile(p, re.I)) for label, p in SHAPES]
BEST_LIFT = 1.3  # an item's posts must do this much better than their average to count


@dataclass
class ItemCount:
    key: str
    label: str
    posts: int
    urls: list[str] = field(default_factory=list[str])
    response: float = 0.0  # its posts' likes and comments, each against their platform's average


@dataclass
class PostItems:
    items: list[ItemCount] = field(default_factory=list[ItemCount])  # most posted first
    shapes: list[tuple[str, int]] = field(default_factory=list[tuple[str, int]])
    best: ItemCount | None = None  # the item their followers answer to most, when it is clear
    posts_read: int = 0


def items_in(text: str) -> list[str]:
    """The item keys one post shows."""
    found = [key for key, _, pattern in _ITEMS if pattern.search(text)]
    return [k for k in found if not set(_NARROWER.get(k, ())) & set(found)]


def count_items(posts: list[tuple[str, str, int, str]]) -> PostItems:
    """`posts`: (text with hashtags and image notes, url, likes and comments, platform) for each
    post. A YouTube video gets far fewer likes than an Instagram post, so each post is compared
    with the average of its own platform."""
    out = PostItems(posts_read=len(posts))
    totals: dict[str, list[int]] = {}
    for _, _, reactions, platform in posts:
        totals.setdefault(platform, []).append(reactions)
    mean = {k: sum(v) / len(v) for k, v in totals.items()}
    by_key: dict[str, ItemCount] = {}
    labels = {k: label for k, label, _ in _ITEMS}
    shapes: dict[str, int] = {}
    for text, url, reactions, platform in posts:
        for key in items_in(text):
            item = by_key.setdefault(key, ItemCount(key, labels[key], 0))
            item.posts += 1
            item.response += reactions / mean[platform] if mean[platform] else 0.0
            if len(item.urls) < 3:
                item.urls.append(url)
        for label, pattern in _SHAPES:
            if pattern.search(text):
                shapes[label] = shapes.get(label, 0) + 1
    order = {k: i for i, (k, _, _) in enumerate(ITEMS)}
    out.items = sorted(by_key.values(), key=lambda i: (-i.posts, order[i.key]))
    out.shapes = sorted(shapes.items(), key=lambda kv: -kv[1])
    rated = [i for i in out.items if i.posts >= 2]
    top = max(rated, key=lambda i: i.response / i.posts, default=None)
    if top is not None and top.response / top.posts >= BEST_LIFT:  # 1.0 is their average
        out.best = top
    return out
