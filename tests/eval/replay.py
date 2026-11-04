"""Offline replay of the deterministic checks over stored research (D73). Free: no network,
no model calls, nothing written.

    python -m tests.eval.replay [--json FILE]

It runs the app's current code over what the database already holds, so running it before and
after a change shows exactly what the change does to real data:
- quote check: every stored quote against the stored page text or post caption it came from;
- sensitive filter: stored verified and inferred claims that the filter would now drop;
- jewellery flags: customers flagged lab-grown, and flags raised by a negated mention;
- citation support: stored openers and talking and personal points that cite web facts which
  do not back them (only when the app has the check, D73).
"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, cast

from sqlalchemy import select

from app.db.session import system_session
from app.models import Claim, Customer, Evidence, Report, SocialPost, Source
from app.research import analyze
from app.research.jewelry import jewelry_profile
from app.research.profile_types import Evidenced

# A mention like "we do not sell lab-grown" or "no lab grown": how often a flag rests on one.
_NEGATED = re.compile(
    r"\b(not|no|never|don't|do not|doesn't|does not|without)\b(?:\W+\w+){0,2}?\W+lab[\s-]?grown",
    re.I,
)


def quotes(db: Any) -> dict[str, Any]:
    rows = db.execute(
        select(Evidence.quote, Evidence.quote_found, Source.text, SocialPost.caption_excerpt)
        .outerjoin(Source, Source.id == Evidence.page_id)
        .outerjoin(SocialPost, SocialPost.id == Evidence.post_id)
        .where(Evidence.quote.is_not(None))
    ).all()
    stored = now = both = checked = 0
    for quote, found_then, page_text, caption in rows:
        source = page_text if page_text is not None else caption
        if source is None:
            continue
        checked += 1
        found_now = analyze.quote_found(quote, source)
        stored += bool(found_then)
        now += found_now
        both += bool(found_then) == found_now
    return {
        "quotes_checked": checked,
        "found_when_stored": stored,
        "found_now": now,
        "agree": both,
        "found_rate_now": round(now / checked, 4) if checked else None,
    }


def sensitive(db: Any) -> dict[str, Any]:
    rows = db.execute(
        select(Claim.text, Customer.company_name)
        .join(Customer, Customer.id == Claim.customer_id)
        .where(Claim.status.in_(("verified", "inferred")), Claim.basis != "erp")
    ).all()
    dropped = sum(1 for text, name in rows if analyze.is_sensitive(text, name))
    return {"claims_checked": len(rows), "would_drop": dropped}


def jewellery(db: Any) -> dict[str, Any]:
    by_customer: dict[Any, list[tuple[str, Evidenced]]] = {}
    negated: Counter[Any] = Counter()
    for customer_id, field, text, status in db.execute(
        select(Claim.customer_id, Claim.field, Claim.text, Claim.status).where(
            Claim.status.in_(("verified", "inferred")), Claim.basis != "erp"
        )
    ).all():
        by_customer.setdefault(customer_id, []).append(
            (field, Evidenced(value=text, status=status, source_url=None, snippet=None))
        )
        if _NEGATED.search(text):
            negated[customer_id] += 1
    flagged = {cid for cid, items in by_customer.items() if jewelry_profile(items).lab_grown}
    return {
        "customers_with_claims": len(by_customer),
        "lab_grown_flagged": len(flagged),
        "flagged_with_a_negated_mention": len(flagged & set(negated)),
    }


def citations(db: Any) -> dict[str, Any]:
    check = getattr(__import__("app.reports.generate", fromlist=["x"]), "citation_supported", None)
    if check is None:
        return {"available": False}
    lines = unsupported = 0
    examples: list[str] = []
    for raw, company_name in db.execute(
        select(Report.pitch, Customer.company_name)
        .join(Customer, Customer.id == Report.customer_id)
        .where(Report.pitch.is_not(None))
    ).all():
        pitch = cast(dict[str, Any], raw or {})
        keys = cast(dict[str, list[str]], pitch.get("claim_keys") or {})
        items: list[tuple[str, list[str]]] = []
        if (opener := pitch.get("opener")) and opener.get("text"):
            items.append((opener["text"], opener.get("claims", [])))
        for group in ("talking_points", "personal_points"):
            for point in cast(list[dict[str, Any]], pitch.get(group) or []):
                items.append((point["text"], point.get("claims", [])))
        for text, refs in items:
            # Only lines that cite website or social facts are checked (record facts aside).
            cited = [
                keys[r][2] for r in refs if r in keys and len(keys[r]) > 2 and keys[r][0] != "erp"
            ]
            if not cited:
                continue
            lines += 1
            if not check(text, cited, company_name):
                unsupported += 1
                if len(examples) < 5:
                    examples.append(text[:120])
    return {"available": True, "lines": lines, "unsupported": unsupported, "examples": examples}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.eval.replay", description=__doc__)
    parser.add_argument("--json", type=Path, help="also write the numbers to this file")
    args = parser.parse_args(argv)
    with system_session() as db:
        result = {
            "quotes": quotes(db),
            "sensitive": sensitive(db),
            "jewellery": jewellery(db),
            "citations": citations(db),
        }
    for name, numbers in result.items():
        print(f"{name}: " + ", ".join(f"{k}={v}" for k, v in numbers.items() if k != "examples"))
    if args.json:
        args.json.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"-> {args.json}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
