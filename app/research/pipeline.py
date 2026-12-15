"""Research pipeline steps. Each step persists its results before the run records it as done,
so a crashed or paused run resumes after its last completed step."""

import datetime as dt
import hashlib
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.crawl.extract import PageFacts, extract
from app.crawl.fetcher import FetchError, FetchResult, PageFetcher, decode_body
from app.crawl.site import Crawl4AIFetcher, crawl_site, normalize
from app.db.session import system_session
from app.llm.router import Router
from app.models import Customer, ProviderCall, ResearchRun, RunStatus, SocialAccount, Source
from app.pii.crypto import cipher_for
from app.pii.vault import matching_hints
from app.research.inputs import ResearchInput
from app.research.search import get_search
from app.research.search_cache import CachedSearch
from app.research.website import resolve_website
from app.social.discovery import (
    compact_handle,
    contact_pages,
    score_candidates,
    sightings_from_page,
)
from app.social.urls import platform_name
from app.social.verify import confirm_profile
from app.sources.base import Adapter, ProfileTarget

WEBSITE_ADAPTER = "website:1"
REJECTED_SITE_GAP = (
    "Website was rejected in Review, so this briefing rests on our records; "
    "add the right website for a fuller one"
)


@dataclass
class StepContext:
    db: Session
    run: ResearchRun
    customer: Customer
    fetcher: PageFetcher
    settings: Settings
    sources: dict[str, list[Adapter]] = field(default_factory=dict[str, list[Adapter]])
    llm: Router | None = None


@dataclass
class StepResult:
    """`stop_with` ends the run early with that status (e.g. review); None continues."""

    stop_with: RunStatus | None = None
    cost_inr: Decimal = Decimal(0)
    gaps: list[str] = field(default_factory=list[str])


Step = tuple[str, Callable[[StepContext], StepResult]]


def website_step(ctx: StepContext) -> StepResult:
    customer = ctx.customer
    if (
        customer.website_status == "confirmed"
        and customer.resolved_website
        and (customer.website_source != "manual")
    ):
        # Confirmed by an earlier run: keep it rather than search and score again. A changed
        # website or email domain in a re-upload resets the status, so this never goes stale.
        return StepResult()
    if customer.website_status in ("confirmed", "rejected") and customer.website_source == "manual":
        # A lead already decided; never overwrite a human decision. Nothing may be taken from
        # a rejected site, but the run goes on like one with no website found: the later steps
        # skip what needs a site and the briefing rests on our records.
        if customer.website_status == "rejected":
            return StepResult(gaps=[REJECTED_SITE_GAP])
        return StepResult()
    from app.research import social_first  # local: it imports this module

    profile = social_first.read_profile_first(ctx)  # a company searched by its social link (D121)
    hints = matching_hints(
        ctx.db, cipher_for(ctx.settings), customer_id=customer.id, country=customer.country
    )
    found = get_search(ctx.settings)
    search = (
        CachedSearch(
            found, tenant_id=customer.tenant_id, max_age_days=ctx.settings.search_cache_days
        )
        if found is not None
        else None
    )
    result = resolve_website(
        ResearchInput.from_customer(customer),
        ctx.fetcher,
        confirm_threshold=ctx.settings.website_confirm_threshold,
        review_floor=ctx.settings.website_review_floor,
        search=search,
        hints=hints,  # matched on this server only; never sent anywhere
        terms=ctx.settings.search_trade_terms,
    )
    # Billable like any source call and counted in the budget. Written in its own transaction:
    # a search is paid for even if this step later fails and rolls back.
    record_provider_calls([
        ProviderCall(
            tenant_id=customer.tenant_id, run_id=ctx.run.id, customer_id=customer.id,
            platform="web", adapter=call.adapter, operation="search", results=call.results,
            units=1, cost_inr=call.cost_inr, latency_ms=call.latency_ms, status=call.status,
            error_kind=call.error_kind,
        )
        for call in result.searches
    ])  # fmt: skip
    if result.page is not None:
        _capture(
            ctx, result.page, result.facts or extract(result.page.text(), result.page.final_url)
        )
    social_first.name_from_site(customer, result)  # one searched by its website (D121)
    customer.website_status = result.outcome
    customer.resolved_website = result.url
    customer.website_confidence = result.confidence
    customer.website_source = result.source
    customer.website_signals = {**result.signals, "attempts": result.attempts}
    gaps = [*profile.gaps, *([result.gap] if result.gap else [])]
    if search is None and result.outcome != "confirmed":
        gaps.append(f"Website search is not set up: add the {ctx.settings.search_provider} key")
    cost = sum((c.cost_inr for c in result.searches), profile.cost_inr)
    if result.outcome == "review":  # 0.5-0.8: a person confirms the site first
        from app.research.priority import rank  # local: priority imports this module

        # Ranked from the record meanwhile; rescored after the review. No snapshot: nothing
        # has been researched, and an empty one made the real pass look like changes (D120).
        rank(ctx)
        return StepResult(stop_with="review", cost_inr=cost, gaps=gaps)
    if result.outcome in ("missing", "rejected"):
        # No usable site: the remaining steps skip the web and the brief uses ERP facts only.
        return StepResult(cost_inr=cost, gaps=gaps or ["No website confirmed"])
    return StepResult(cost_inr=cost, gaps=gaps)


def record_provider_calls(rows: list[ProviderCall]) -> None:
    """Write provider-call ledger rows at once, outside the step's transaction."""
    if not rows:
        return
    with system_session() as db:
        db.add_all(rows)
        db.commit()


def _capture(ctx: StepContext, page: FetchResult, facts: PageFacts) -> Source:
    """Store a fetched page immutably with its hash (SI-1)."""
    source = Source(
        tenant_id=ctx.customer.tenant_id,
        customer_id=ctx.customer.id,
        run_id=ctx.run.id,
        url=page.url[:2048],
        final_url=page.final_url[:2048],
        fetched_at=dt.datetime.now(dt.UTC),
        http_status=page.status,
        content_type=(page.content_type or "")[:100] or None,
        content_hash=hashlib.sha256(page.body).hexdigest(),
        raw=page.body,
        title=facts.title[:500] if facts.title else None,
        text=facts.text,
        adapter=WEBSITE_ADAPTER,
    )
    ctx.db.add(source)
    return source


def _stored(ctx: StepContext, url: str) -> Source | None:
    """The newest stored copy of exactly this page (any run), if there is one.

    Copies emptied by retention (raw body cleared, D35) are not copies any more: reusing one
    would crawl an empty page, so the page is fetched again instead.
    """
    key = normalize(url)
    # Addresses only, then the one matching row (D73): loading every stored page's raw body
    # for each crawled page made the crawl step's database work grow with the square of pages.
    for source_id, page_url, final_url in ctx.db.execute(
        select(Source.id, Source.url, Source.final_url)
        .where(
            Source.customer_id == ctx.customer.id,
            Source.adapter == WEBSITE_ADAPTER,
            func.octet_length(Source.raw) > 0,
        )
        .order_by(Source.fetched_at.desc())
    ).all():
        if normalize(final_url) == key or normalize(page_url) == key:
            return ctx.db.get(Source, source_id)
    return None


def _as_fetched(source: Source) -> FetchResult:
    return FetchResult(
        url=source.url, final_url=source.final_url, status=source.http_status,
        content_type=source.content_type, body=source.raw, truncated=False,
    )  # fmt: skip


def _homepage(ctx: StepContext) -> tuple[str, PageFacts] | None:
    """The confirmed homepage: reuse a stored copy, else fetch it (manual confirmations)."""
    customer = ctx.customer
    source = _stored(ctx, customer.resolved_website) if customer.resolved_website else None
    if source is not None and same_site(source.final_url, customer.resolved_website):
        html = decode_body(source.raw, source.content_type)
        return source.final_url, extract(html, source.final_url)
    if not customer.resolved_website:
        return None
    try:
        page = ctx.fetcher.fetch(customer.resolved_website)
    except FetchError:
        return None
    if page.status >= 400:
        return None
    facts = extract(page.text(), page.final_url)
    _capture(ctx, page, facts)
    return page.final_url, facts


def same_site(a: str, b: str | None) -> bool:
    def host(url: str) -> str:
        return (urlsplit(url).hostname or "").removeprefix("www.")

    return b is not None and host(a) == host(b)


MAX_LINK_CHECKS = 8


def check_profile_url(fetcher: PageFetcher, url: str) -> bool | None:
    """Whether a social profile URL still resolves: False only for a definite 404/410; None
    when the platform blocks automated checks (robots.txt, login walls, rate limits)."""
    try:
        page = fetcher.fetch(url)
    except FetchError:
        return None
    if page.status in (404, 410):
        return False
    return True if page.status < 400 else None


_crawl4ai: dict[str, Crawl4AIFetcher] = {}
_crawl4ai_lock = threading.Lock()


def _crawl_fetcher(ctx: StepContext) -> PageFetcher:
    if ctx.settings.crawler_backend != "crawl4ai":
        return ctx.fetcher
    url = ctx.settings.crawl4ai_url
    with _crawl4ai_lock:
        if url not in _crawl4ai:
            _crawl4ai[url] = Crawl4AIFetcher(
                url, host_interval=ctx.settings.crawler_domain_interval_seconds
            )
        return _crawl4ai[url]


HOME_REUSE = dt.timedelta(days=1)


def crawl_step(ctx: StepContext) -> StepResult:
    """Up to 30 pages of the confirmed site, about/products/services/contact first."""
    customer = ctx.customer
    if customer.website_status != "confirmed" or not customer.resolved_website:
        return StepResult()  # the website step already says why there is nothing to crawl
    home = _stored(ctx, customer.resolved_website)
    # A homepage stored in the last day is reused (the website step just fetched it); an older
    # one is fetched again, so Fetch Latest Details sees today's site (D119).
    recent = home is not None and dt.datetime.now(dt.UTC) - home.fetched_at < HOME_REUSE
    pages = crawl_site(
        _crawl_fetcher(ctx),
        customer.resolved_website,
        max_pages=ctx.settings.crawl_max_pages,
        first=_as_fetched(home) if home is not None and recent else None,
        parallel=ctx.settings.crawler_host_concurrency,
    )
    for crawled in pages:
        stored = _stored(ctx, crawled.page.final_url)
        # A page whose content changed is stored again as a new copy; the old one stays.
        if stored is None or stored.content_hash != hashlib.sha256(crawled.page.body).hexdigest():
            _capture(ctx, crawled.page, crawled.facts)
            ctx.db.flush()
    if not pages:
        return StepResult(gaps=["Website pages could not be crawled"])
    return StepResult()


def social_step(ctx: StepContext) -> StepResult:
    customer = ctx.customer
    if customer.website_status != "confirmed":
        return StepResult(gaps=["No confirmed website, so social profiles were not looked for"])
    home = _homepage(ctx)
    if home is None:
        return StepResult(gaps=["Confirmed website could not be fetched for social links"])
    home_url, home_facts = home

    sightings = sightings_from_page(home_facts, home_url, "home")
    for url in contact_pages(home_facts, home_url):
        stored = _stored(ctx, url)  # the crawl usually has it already
        if stored is not None:
            page = _as_fetched(stored)
        else:
            try:
                page = ctx.fetcher.fetch(url)
            except FetchError:
                continue  # a missing contact page is not worth a gap
        if page.status >= 400:
            continue
        facts = extract(page.text(), page.final_url)
        if stored is None:
            _capture(ctx, page, facts)
        sightings += sightings_from_page(facts, page.final_url, "contact")

    candidates = score_candidates(
        sightings, company_key=customer.company_key, domain=customer.business_domain,
        site=customer.resolved_website, names=(customer.trading_name,),
    )  # fmt: skip
    checked, broken = 0, list[str]()
    existing = {
        (a.platform, a.handle): a
        for a in ctx.db.scalars(
            select(SocialAccount).where(SocialAccount.customer_id == customer.id)
        )
    }
    for candidate in candidates:
        ref = candidate.ref
        account = existing.get((ref.platform, ref.handle))
        if account is not None and account.decided_by is not None:
            continue  # a lead already decided; never overwrite a human decision
        if account is None:
            account = SocialAccount(
                tenant_id=customer.tenant_id,
                customer_id=customer.id,
                platform=ref.platform,
                handle=ref.handle,
                url=ref.url,
                match_score=candidate.score,
                status=candidate.status,
                discovered_via=candidate.discovered_via,
            )
            ctx.db.add(account)
        account.run_id = ctx.run.id
        account.match_score = candidate.score
        account.status = candidate.status
        account.match_signals = dict(candidate.signals)
        account.discovered_via = candidate.discovered_via
        if ref.personal:
            account.account_type = "personal"  # skipped and logged (FR-9)
            continue
        if account.status == "review" and "multiple_candidates" not in candidate.signals:
            _confirm_from_profile(ctx, account, ref.url)
        if checked < MAX_LINK_CHECKS and account.status != "rejected":
            checked += 1
            resolves = check_profile_url(ctx.fetcher, account.url)
            account.match_signals = {**account.match_signals, "resolves": resolves}
            if resolves is False:
                account.status = "review"  # a dead link is never used without a person's say
                broken.append(
                    f"{platform_name(ref.platform)} link on the website is broken ({ref.handle})"
                )

    # A spelling variant an earlier pass stored separately ("1800-loose-diamonds" next to
    # "1800loosediamonds") is the same profile: set it aside unless a person decided on it.
    chosen = {(c.ref.platform, compact_handle(c.ref.handle)): c.ref.handle for c in candidates}
    for (platform, handle), account in existing.items():
        same = chosen.get((platform, compact_handle(handle)))
        if same is not None and same != handle and account.decided_by is None:
            account.status = "rejected"
            account.match_signals = {**(account.match_signals or {}), "same_profile_as": same}

    gaps: list[str] = list(broken)
    if not candidates:
        gaps.append("No social profiles are linked from the website")
    waiting = sum(1 for c in candidates if c.status == "review")
    if waiting:
        gaps.append(f"{waiting} social profile{'s' if waiting != 1 else ''} awaiting review")
    return StepResult(gaps=gaps)


def _confirm_from_profile(ctx: StepContext, account: SocialAccount, url: str) -> None:
    """A profile the website alone could not prove (e.g. a YouTube channel linked only by its
    id) is looked up with a free official API; a matching title or a link back to the site
    accepts it. Platforms without such an adapter are left in review."""
    from app.admin import settings as tenant_settings  # local: admin imports research modules

    customer = ctx.customer
    switches = tenant_settings.for_tenant(ctx.db, customer.tenant_id)
    adapters = [
        a
        for a in ctx.sources.get(account.platform, [])
        if tenant_settings.adapter_enabled(switches, account.platform, a.name)
    ]
    confirmation = confirm_profile(
        adapters,
        ProfileTarget(account.platform, account.handle, url),
        score=account.match_score,
        names=(customer.company_key, customer.trading_name, customer.company_name),
        site=customer.resolved_website,
    )
    if confirmation is None:
        return
    record_provider_calls([
        ProviderCall(
            tenant_id=account.tenant_id, run_id=ctx.run.id, customer_id=account.customer_id,
            platform=account.platform, adapter=call.adapter, operation=call.operation,
            results=call.results, units=call.units, cost_inr=call.cost_inr,
            latency_ms=call.latency_ms, status=call.status, error_kind=call.error_kind,
        )
        for call in confirmation.calls
    ])  # fmt: skip
    account.match_score = confirmation.score
    account.match_signals = {**(account.match_signals or {}), **confirmation.signals}
    if confirmation.accepted:
        account.status = "accepted"


# The ordered step list lives in app.research.steps (it also imports later-milestone steps).
