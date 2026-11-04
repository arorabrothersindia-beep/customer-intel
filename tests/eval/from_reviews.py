"""Build the golden set from the team's own Review decisions (D73).

    python -m tests.eval.from_reviews [--out tests/eval/golden/golden.json]

Every customer whose website a person decided in Review becomes a golden company:
- confirmed or set by a person: `expected.website` is that site; the other candidates the
  machine had scored go to `expected.not_website`;
- rejected by a person: `expected.website` is null and the rejected candidates go to
  `expected.not_website`.
Profiles: `expected.social` holds the company's accepted profiles (none flagged wrong), and
`expected.not_social` the ones a person rejected directly in Review (rejections that only
followed a rejected website are left out).

Company-level fields only (name, city, region, country, the website column and a business
email domain), never a contact person, phone number or address. The file is ignored by git.
Re-run it whenever more customers have been reviewed: the benchmark grows with the team's work.
Facts written by hand (`expected.facts`) are kept from the file being replaced, and from
`facts.json` beside it, for every company whose expected website has not changed.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from sqlalchemy import select

from app.db.session import system_session
from app.intake.normalize import is_listing_host
from app.models import AuditLog, Customer, SocialAccount
from app.social.urls import parse_profile
from tests.eval.golden import GOLDEN_VERSION, parse_golden

GOLDEN = Path(__file__).parent / "golden" / "golden.json"
FACTS_GOLDEN = GOLDEN.with_name("facts.json")
DECIDED = ("website.confirm", "website.set_url", "website.reject")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").casefold().removeprefix("www.")


def _candidates(signals: dict[str, Any] | None) -> list[str]:
    found: list[str] = []
    for item in cast(list[object], (signals or {}).get("candidates") or []):
        url = cast(dict[str, Any], item).get("url") if isinstance(item, dict) else None
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            found.append(url)
    return found


def build() -> dict[str, Any]:
    companies: list[dict[str, Any]] = []
    with system_session() as db:
        latest: dict[str, str] = {}
        for target, action in db.execute(
            select(AuditLog.target, AuditLog.action)
            .where(AuditLog.action.in_(DECIDED))
            .order_by(AuditLog.created_at)
        ).all():
            if target:
                latest[target] = action
        direct_rejects = set(
            db.scalars(select(AuditLog.target).where(AuditLog.action == "profile.rejected"))
        )
        customers = db.scalars(
            select(Customer)
            .where(Customer.id.in_(list(latest)), Customer.status != "merged")
            .order_by(Customer.source_row)
        ).all()
        for c in customers:
            action = latest[str(c.id)]
            if action == "website.reject" or c.website_status != "confirmed":
                expected = None
            else:
                expected = c.resolved_website
            if action != "website.reject" and not expected:
                continue  # decided, but the site has since gone; no clear answer
            listing = None
            if expected and is_listing_host(_host(expected)):
                # A person gave an Instagram or Facebook page as the "website": the company has
                # no site of its own, and that page is one of its profiles.
                listing, expected = expected, None
            wrong = [
                url for url in dict.fromkeys(_candidates(c.website_signals))
                if expected is None or _host(url) != _host(expected)
            ]  # fmt: skip
            accounts = db.scalars(
                select(SocialAccount).where(SocialAccount.customer_id == c.id)
            ).all()
            social = [
                a.url for a in accounts
                if a.status == "accepted" and (ref := parse_profile(a.url)) and not ref.personal
            ]  # fmt: skip
            if listing and parse_profile(listing) and listing not in social:
                social.append(listing)
            not_social = [
                a.url for a in accounts
                if a.status == "rejected" and str(a.id) in direct_rejects and parse_profile(a.url)
            ]  # fmt: skip
            domain = None if c.website_url else c.business_domain
            companies.append(
                {
                    "id": f"c-{str(c.id)[:8]}",
                    "input": {
                        "company_name": c.company_name or c.trading_name or "(no name)",
                        "city": c.city,
                        "region": c.region,
                        "country": c.country,
                        "email_domain": domain,
                        "website": c.website_url,
                    },
                    "expected": {
                        "website": expected,
                        "not_website": wrong,
                        "social": social if expected or listing else [],
                        "not_social": not_social,
                        "facts": [],
                    },
                    "notes": {
                        "website.confirm": "A person confirmed the machine's site in Review.",
                        "website.set_url": "A person entered the right site in Review.",
                        "website.reject": "A person rejected the machine's candidate(s).",
                    }[action],
                }
            )
    return {
        "version": GOLDEN_VERSION,
        "about": "Built by tests/eval/from_reviews.py from Review decisions. Company facts only.",
        "companies": companies,
    }


def carry_facts(data: dict[str, Any], *previous: dict[str, Any]) -> int:
    """Keep hand-written facts from earlier golden files; returns how many companies kept some.
    Facts belong to a website: a company whose expected site changed (or is gone) keeps none."""
    old: dict[str, tuple[str | None, list[str]]] = {}
    for doc in previous:
        for c in doc.get("companies", []):
            if facts := c.get("expected", {}).get("facts"):
                old.setdefault(c["id"], (c["expected"].get("website"), facts))
    kept = 0
    for c in data["companies"]:
        site, facts = old.get(c["id"], (None, []))
        new_site = c["expected"]["website"]
        if facts and site and new_site and _host(site) == _host(new_site):
            c["expected"]["facts"] = list(facts)
            kept += 1
    return kept


def _read(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.eval.from_reviews", description=__doc__)
    parser.add_argument("--out", type=Path, default=GOLDEN)
    args = parser.parse_args(argv)
    data = build()
    kept = carry_facts(data, _read(args.out), _read(FACTS_GOLDEN))
    parse_golden(data)  # the same checks the eval runs: refuses personal keys and bad URLs
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    rows = data["companies"]
    with_site = sum(1 for r in rows if r["expected"]["website"])
    print(
        f"{len(rows)} companies ({with_site} with a site, {len(rows) - with_site} without), "
        f"{sum(len(r['expected']['social']) for r in rows)} profiles, "
        f"{sum(len(r['expected']['not_social']) for r in rows)} rejected profiles, "
        f"facts kept for {kept} -> {args.out}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
