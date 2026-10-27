"""Official Instagram (Business Discovery) and Facebook (Page Public Content Access) adapters.

Both need Meta business verification and app review (PRD: apply in week 1). Until approved
they are switched off: no credentials -> "unavailable", so the chain falls through to the
provider. Implement against the Graph API once access is granted.
"""

from decimal import Decimal
from typing import Literal

from app.sources.base import CallRecord, Post, ProfileMeta, ProfileTarget, SourceError


class PendingOfficialAdapter:
    ready = False  # left out of the chains until Meta approves the app (no credentials yet)

    def __init__(self, name: str) -> None:
        self.name = name

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal:
        return Decimal(0)

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        raise SourceError("unavailable", f"{self.name} is not approved yet")

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        raise SourceError("unavailable", f"{self.name} is not approved yet")
