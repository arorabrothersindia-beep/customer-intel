"""Confirm a profile the website alone cannot prove, from the profile itself (free API calls).

A channel linked only by its numeric id ("channel:UC...") says nothing about whose it is, so it
waits for a person. The YouTube Data API returns the channel's title, @handle and description:
when the title or handle matches the company, or the description links back to the confirmed
website, the profile is the company's own and the website's link counts in full.
"""

from dataclasses import dataclass, field
from typing import Any

from app.social.discovery import ACCEPT_AT, UNLIKE_NAME, domain_label, name_similarity
from app.sources.base import Adapter, CallRecord, ProfileTarget, SourceError

MATCHING_NAME = 0.8  # a channel title this close to the company or domain name is theirs


@dataclass
class Confirmation:
    score: float
    signals: dict[str, Any]
    calls: list[CallRecord] = field(default_factory=list[CallRecord])

    @property
    def accepted(self) -> bool:
        return self.score >= ACCEPT_AT


def confirm_profile(
    adapters: list[Adapter],
    target: ProfileTarget,
    *,
    score: float,
    names: tuple[str | None, ...],
    site: str | None,
) -> Confirmation | None:
    """Look the profile up with a free official adapter and return the new score, or None
    when there is no such adapter or the lookup failed (the profile then stays in review)."""
    free = [
        a
        for a in adapters
        if a.estimate_cost("profile", 1) == 0 and ("api" in a.name or "official" in a.name)
    ]
    if not free:
        return None
    try:
        meta, call = free[0].profile(target)
    except SourceError as exc:
        return Confirmation(score, {"profile_check": exc.kind}, [exc.record] if exc.record else [])
    snippet: dict[str, Any] = meta.raw.get("snippet") or {}
    handle = str(snippet.get("customUrl") or meta.raw.get("username") or "")
    title = meta.display_name or ""
    label = domain_label(site)
    similarity = max(
        name_similarity(title, names, (label,)), name_similarity(handle, names, (label,))
    )
    # The profile's own website field (Instagram) or its description (YouTube) naming the site.
    links_back = bool(label and label in f"{meta.external_url or ''} {meta.bio or ''}".lower())
    signals: dict[str, Any] = {
        "profile_title": title[:120],
        "title_similarity": round(similarity, 2),
        "links_back": links_back,
    }
    evidence = 1.0 if links_back else similarity if similarity >= MATCHING_NAME else 0.0
    new = min(score + 0.20 * evidence, 1.0)
    if similarity < UNLIKE_NAME and (handle or title):
        # A link back from a channel whose name and title are nothing like the company's is
        # often a staff member's or a partner's own account (D73): a person decides.
        signals["unlike_name"] = True
        new = min(new, ACCEPT_AT - 0.01)
    return Confirmation(round(new, 3), signals, [call])
