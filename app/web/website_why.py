"""Why Culet asks whether a website is theirs (D142), in words a salesperson follows.

Luke (11 Dec): the contact screen showed the website, yet Culet asked about another one. Their
own site answered HTTP 402 to Culet's server, so Culet searched and found another. Many US
sites refuse visits from India, so the question says the site could not be opened from Culet's
server in India and shows the error it gave, instead of guessing that the site is gone.
"""

import re
from typing import Any

from app.models import Customer
from app.research.website import registrable

# What an error code means, in a word or two ("error 402 (store unavailable)").
MEANING = {
    "401": "login required", "402": "store unavailable", "403": "access denied",
    "404": "page not found", "409": "request refused", "410": "page removed",
    "429": "too many visits", "500": "server error", "502": "server error",
    "503": "site unavailable", "504": "server not answering",
}  # fmt: skip
OTHER = {
    "connection failed": "no connection", "timed out": "no answer in time",
    "host not found": "address not found", "no host": "address not found",
    "disallowed by robots.txt": "the site asks robots not to visit",
}  # fmt: skip


def bare(url: str | None) -> str:
    """ozeljewelry.com for https://www.ozeljewelry.com/."""
    text = url or ""
    for start in ("https://", "http://", "www."):
        text = text.removeprefix(start)
    return text.rstrip("/")


def _host(url: str) -> str:
    return registrable(bare(url).split("/")[0].split(":")[0].casefold())


def plain_error(error: str) -> str:
    """The error as the site gave it, with what it means: "error 402 (store unavailable)"."""
    if m := re.fullmatch(r"HTTP (\d{3})", error.strip()):
        code = m.group(1)
        meaning = MEANING.get(code) or ("server error" if code.startswith("5") else "")
        return f"error {code} ({meaning})" if meaning else f"error {code}"
    return OTHER.get(error.strip(), error.strip() or "it didn't open")


def _first_code(errors: list[str]) -> str:
    """The error to show among several tries (https, www, http): an answer from the site beats
    no connection, since it says what the site itself replied."""
    codes = [e for e in errors if e.startswith("HTTP ")]
    return plain_error(codes[0] if codes else errors[0] if errors else "")


def record_error(c: Customer) -> str | None:
    """The error the website in their record gave Culet, when a search replaced it."""
    signals: dict[str, Any] = c.website_signals or {}
    own, found = c.website_url, c.resolved_website
    if not (own and found) or _host(own) == _host(found):
        return None
    tries = [a for a in signals.get("attempts", []) if _host(str(a.get("url", ""))) == _host(own)]
    return _first_code([str(a.get("error", "")) for a in tries]) if tries else None


def website_why(c: Customer) -> str:
    """One or two sentences under "Is this their website?"."""
    if (error := record_error(c)) is not None:
        return (
            f"Culet couldn't open the website in their record, {bare(c.website_url)}, from its "
            f"server in India: {error}. Some sites block visits from India, so it may still open "
            "for you. Culet searched instead and found the site below, but isn't sure it is "
            "theirs. Open it, then answer."
        )
    if (c.website_signals or {}).get("refused_bots"):
        return (
            "Their website turns automated visits away, so Culet couldn't check it. Open it, "
            "then answer. Research goes on from there."
        )
    return (
        "Culet found a site but isn't sure it is theirs. Open it, then answer. "
        "Research goes on from there."
    )
