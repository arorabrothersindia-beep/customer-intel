"""Before you call (D113): what a rep should know about a prospect before the first call, put
together from the research already done (no model call): who they are, what they sell most,
how they buy, what is new, why they may need us, whether they are worth it, and what is still
unknown and should be asked. Every line says where it comes from, or that nothing was found.
"""

from dataclasses import dataclass
from typing import Any

from app.models import Customer
from app.reports.view import ReportView
from app.research.social_signals import SocialSignals


@dataclass
class PrepLine:
    label: str
    text: str
    refs: list[int]
    url: str | None = None
    missing: bool = False  # nothing found: the rep should ask instead of assume


_LEVEL = {"high": "High", "medium": "Medium", "low": "Low"}


def before_you_call(v: ReportView, trade: dict[str, Any], customer: Customer) -> list[PrepLine]:
    lines: list[PrepLine] = []
    social: SocialSignals | None = trade.get("social")

    # 1. Who they are.
    kinds: list[str] = trade.get("kinds") or []
    who = ", ".join(kinds) if kinds else None
    if v.summary:
        lines.append(PrepLine("Who they are", v.summary.text if not who
                              else f"{who}. {v.summary.text}", v.summary.refs))  # fmt: skip
    elif who:
        lines.append(PrepLine("Who they are", who, []))
    else:
        lines.append(PrepLine("Who they are", "Not found online: ask what they do and sell.", [],
                              missing=True))  # fmt: skip

    # 2. What they sell most: their own posts when there are some, else the trade topics.
    if social and social.mix:
        top = ", ".join(f"{label.lower()} ({n} of {social.posts_read} posts)"
                        for label, n, _ in social.mix[:3])  # fmt: skip
        lines.append(PrepLine("What they sell most", f"Their recent posts show {top}.", []))
    elif trade.get("labels"):
        lines.append(PrepLine("What they sell", ", ".join(trade["labels"]) + ".", []))
    else:
        lines.append(PrepLine("What they sell", "Not found: ask what sells best for them.", [],
                              missing=True))  # fmt: skip

    # 3. How they buy, and their history with us.
    with_us = (
        f"last ordered from us on {customer.last_sale_on:%d %b %Y}" if customer.last_sale_on
        else "no order from us yet" if customer.segment else "not in our records"
    )  # fmt: skip
    labels: list[str] = trade.get("labels") or []
    channel = [x.lower() for x in labels if x in ("Wholesale", "Retail")]
    terms = " Their site mentions trade terms (memo, consignment or minimums)." if (
        "Trade terms" in labels) else ""  # fmt: skip
    how = f"{' and '.join(channel).capitalize()} business; {with_us}." if channel else (
        f"{with_us.capitalize()}.")  # fmt: skip
    lines.append(PrepLine("How they buy", how + terms, []))

    # 3b. Reputation: their Google listing (D114).
    google: dict[str, Any] | None = trade.get("google")
    if google and google.get("rating") is not None:
        count = google.get("rating_count")
        lines.append(PrepLine(
            "Reputation", f"Google rating {google['rating']:g}"
            + (f" from {count} reviews" if count is not None else "")
            + (f" ({google['category']})" if google.get("category") else "") + ".",
            [], url=google.get("url"),
        ))  # fmt: skip

    # 4. What is new: a launch post, else a growth or supply opening.
    openings: list[dict[str, Any]] = trade.get("openings") or []
    if social and social.launches:
        post = social.launches[0]
        lines.append(PrepLine("What is new", f"{post.day:%d %b}: {post.excerpt[:140]}", [],
                              url=post.url))  # fmt: skip
    elif growth := next((o for o in openings if o["title"].startswith("Growing")), None):
        lines.append(PrepLine("What is new", f"{growth['title']}: {growth['quote'] or ''}"[:200],
                              [], url=growth.get("url")))  # fmt: skip
    else:
        lines.append(PrepLine("What is new", "Nothing recent found: ask what they are working "
                              "on this season.", [], missing=True))  # fmt: skip

    # 5. Why they may need us: the likely needs, else the openings.
    if v.likely_needs:
        first = v.likely_needs[0]["need"]
        lines.append(PrepLine("Why they may need us", first.text, first.refs))
    elif openings:
        lines.append(PrepLine("Why they may need us", "; ".join(
            f"{o['title']}: {o['need']}" for o in openings[:2]), []))  # fmt: skip
    else:
        lines.append(PrepLine("Why they may need us", "No clear need found: listen for one "
                              "before offering anything.", [], missing=True))  # fmt: skip

    # 6. Worth it, and 7. what is still unknown.
    a = v.assessment or {}
    if a.get("potential"):
        reason = a.get("priority_reason") or a.get("potential_reason")
        lines.append(PrepLine(
            "Worth the call?",
            f"Potential {_LEVEL[a['potential']]}, priority {_LEVEL[a['priority']]}."
            + (f" {reason.text}" if reason else ""),
            reason.refs if reason else [],
        ))  # fmt: skip
    findings: list[dict[str, Any]] = a.get("findings") or []
    unknown = [str(f["label"]).lower() for f in findings if f.get("status") == "not_available"]
    if unknown:
        lines.append(PrepLine("Still unknown: ask", ", ".join(unknown[:4]).capitalize() + ".",
                              [], missing=True))  # fmt: skip
    return lines
