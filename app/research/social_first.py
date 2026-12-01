"""Research that starts from a link instead of a name (D121).

A social profile: someone searched for a company by its Instagram, Facebook or YouTube page, so
its website is not known yet. The profile is read first; the link in its bio is tried as their
website and its display name replaces the bare handle. The website step then scores that site
like any other: nothing is confirmed on the profile's word alone. A website: the company takes
its name from the site itself.
"""

import re
from urllib.parse import urlsplit

from sqlalchemy import select

from app.intake.normalize import company_key, is_listing_host, normalize_website
from app.models import Customer, SocialAccount
from app.research.pipeline import StepContext, StepResult
from app.research.website import WebsiteResult, registrable


def _clean_name(value: str | None) -> str | None:
    """A display name without its slogan or emoji: "Avi & Co. 💎 | NYC Jeweler" -> "Avi & Co."."""
    name = re.split(r"\s*[|:\u2022\u00b7\u2013\u2014]\s*", value or "")[0]  # bullets and dashes
    name = " ".join(re.sub(r"[^\w\s&'\u2019.,()+/-]", " ", name).split()).strip(" ,-/")
    return name[:300] if company_key(name) else None


def read_profile_first(ctx: StepContext) -> StepResult:
    """Collect the searched profile and take the website and name it states. Nothing to do for
    any other company, or once the website is known."""
    customer = ctx.customer
    if customer.website_url or customer.business_domain:
        return StepResult()
    accounts = [
        a
        for a in ctx.db.scalars(
            select(SocialAccount).where(
                SocialAccount.customer_id == customer.id, SocialAccount.status == "accepted"
            )
        )
        if (a.match_signals or {}).get("searched")
    ]
    if not accounts:
        return StepResult()
    from app.research.collect import collect_step  # local: collect imports the pipeline

    # The later collect step skips what this read (its 30-day cache), so nothing is paid twice.
    result = collect_step(ctx)
    for account in accounts:
        meta = account.profile_meta or {}
        site, host, issue = normalize_website(meta.get("external_url"))
        if site and not issue and not is_listing_host(urlsplit(site).hostname):
            customer.website_url = site
            customer.business_domain = host
        name = _clean_name(meta.get("display_name"))
        if name and (account.match_signals or {}).get("named_from_handle"):
            customer.company_name = name
            customer.company_key = company_key(name)
    ctx.db.flush()
    return result


NOT_NAMES = {"home", "homepage", "home page", "welcome", "shop", "store", "online store", "index"}


def _site_name(names: list[str], label: str) -> str:
    """The name a site gives itself: the part of it that the domain spells, else the strongest
    one, else the domain. "Home - Avi & Co | NYC" on aviandco.com -> "Avi & Co"."""
    pieces = [
        piece
        for name in names
        for piece in (
            _clean_name(p) for p in re.split(r"\s[-|:\u2022\u00b7\u2013\u2014]\s|\|", name)
        )
        if piece and piece.casefold() not in NOT_NAMES and len(piece) <= 80
    ]
    for piece in pieces:
        key = re.sub(r"[^a-z0-9]", "", (company_key(piece) or ""))
        if len(key) >= 3 and (key in label or label in key):
            return piece
    return pieces[0] if pieces else label


def name_from_site(customer: Customer, result: WebsiteResult) -> None:
    """A company searched by its website has no name yet: take the site's own. The person gave
    this site, so a jewellery site needs no second question; one that redirects elsewhere or
    does not mention the trade still waits for a person."""
    if customer.company_name or result.source != "supplied" or result.facts is None:
        return
    if result.outcome == "rejected" or not result.url:
        return
    host = registrable(normalize_website(result.url)[1] or "")
    name = _site_name(result.facts.site_names, host.split(".")[0])
    customer.company_name, customer.company_key = name, company_key(name)
    if result.signals.get("trade") and not result.signals.get("redirected_from"):
        result.outcome = "confirmed"
        result.signals["named_from_site"] = True
