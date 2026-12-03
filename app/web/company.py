"""One company as the dashboard shows it after a search (D123): its research under way, or who
they are and the five points, with any social pages someone still has to accept or remove."""

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.chat.find import progress
from app.config import get_settings
from app.fmt import name_case
from app.models import Customer, SocialAccount
from app.ops.health import live_workers
from app.reports.quick import Quick, quick
from app.reports.view import build_view, latest_report
from app.research.snapshots import logo_data_uri
from app.social.review import undecided
from app.web.history import latest_snapshot


@dataclass(frozen=True)
class Page:
    """A social page to accept or remove, with why Culet is not sure."""

    id: str
    url: str
    shown: str
    evidence: str
    closest: bool


@dataclass(frozen=True)
class Group:
    platform: str
    accounts: list[Page]


@dataclass
class CompanyResult:
    customer: Customer
    name: str
    progress: dict[str, Any]
    quick: Quick | None = None
    site: str | None = None
    logo: str | None = None
    accounts: list[SocialAccount] = field(default_factory=list[SocialAccount])
    groups: list[Group] = field(default_factory=list[Group])
    error: str | None = None


def company_name(c: Customer) -> str:
    site = c.resolved_website or c.website_url or ""
    for start in ("https://", "http://", "www."):
        site = site.removeprefix(start)
    return name_case(c.trading_name or c.company_name) or site.rstrip("/") or "this company"


def research_state(db: Session, customer: Customer) -> dict[str, Any]:
    state = progress(db, customer)
    # Nothing moves without the research worker: say so instead of waiting forever.
    state["worker_down"] = state["busy"] and not live_workers(db, get_settings())
    return state


_VIA = {
    "same_as": "named as theirs in their website's own data",
    "placement": "linked from the top or bottom of their website",
    "embed": "shown on their website",
    "contact_page": "linked from their contact page",
    "body": "only mentioned in their website's text",
}


def _via(account: SocialAccount) -> str | None:
    """Where the strongest link to it was, in _VIA's order."""
    signals = account.match_signals or {}
    seen = cast(list[str], signals.get("via") or [account.discovered_via])
    return next((v for v in _VIA if v in seen), None)


def _strength(account: SocialAccount) -> tuple[float, int]:
    """Best match first; at the same score, the one their website shows most prominently."""
    via = _via(account)
    return account.match_score, -list(_VIA).index(via) if via else -len(_VIA)


def _evidence(account: SocialAccount) -> str:
    signals = account.match_signals or {}
    via = _via(account)
    said = [_VIA[via]] if via else []
    alike = float(signals.get("handle_similarity") or 0)
    if account.handle.startswith(("id:", "channel:")):
        said.append("the address has no name in it")
    elif alike >= 0.9:
        said.append("the name matches")
    elif alike < 0.5:
        said.append("the name is different")
    if signals.get("resolves") is False:
        said.append("the link does not open")
    if account.followers:
        said.append(f"{account.followers:,} followers")
    text = ", ".join(said) or "no clear sign either way"
    return f"{text[:1].upper()}{text[1:]}."


def groups_to_decide(db: Session, customer: Customer) -> list[Group]:
    """The pages someone must accept or remove, by platform, the closest match first."""
    out: list[Group] = []
    for platform, accounts in undecided(db, customer).items():
        ranked = sorted(accounts, key=_strength, reverse=True)
        clear = len(ranked) > 1 and _strength(ranked[0]) > _strength(ranked[1])
        pages = [
            Page(
                str(a.id), a.url,
                a.handle.split("/")[-1] if not a.handle.startswith(("id:", "channel:")) else
                "Page without a name",
                _evidence(a), clear and a is ranked[0],
            )
            for a in ranked
        ]  # fmt: skip
        out.append(Group(platform, pages))
    return out


def load(db: Session, customer: Customer, *, error: str | None = None) -> CompanyResult:
    from app.web.routes_reports import trade_card  # imported late: the report page imports us

    result = CompanyResult(
        customer, company_name(customer), research_state(db, customer), error=error
    )
    report = latest_report(db, customer.id)
    if report is None:
        return result
    view = build_view(db, customer, report)
    trade = trade_card(db, customer, view.run.id, social=True)
    snap = latest_snapshot(db, customer)
    result.quick = quick(view, trade, now=dt.datetime.now(dt.UTC))
    result.site = cast(str | None, trade["site"])
    result.logo = logo_data_uri(snap.logo_png) if snap else None
    result.accounts = list(view.accounts)
    result.groups = groups_to_decide(db, customer)
    return result


def find_customer(db: Session, customer_id: Any) -> Customer | None:
    """A company of this workspace by id; None when there is none or it was merged away."""
    return db.scalar(
        select(Customer).where(Customer.id == customer_id, Customer.status != "merged")
    )
