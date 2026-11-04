"""Runs the research pipeline's own steps for one golden company, in memory.

The functions the worker calls run unchanged: website resolution, the site crawl, social
discovery and the analysis (extraction, the verbatim-quote check, verification). Only the
database is left out: pages stay in memory, and each model and search call is kept as the
record the worker would write to llm_calls / provider_calls.

This mirrors website_step, crawl_step and social_step in app/research/pipeline.py and
load_docs/analyze_step in app/research/analyze.py; keep it in step when those change.
Contact hints (phone, postcode) are not used, so website confidence is a little lower here
than in the worker, never higher. Social posts and images are not collected.
"""

import time
from dataclasses import dataclass, field
from decimal import Decimal

from app.config import Settings
from app.crawl.extract import extract
from app.crawl.fetcher import FetchError, FetchResult, PageFetcher
from app.crawl.site import CrawledPage, crawl_site
from app.crawl.site import normalize as normalize_url
from app.crawl.site import priority as crawl_priority
from app.llm.router import Budget, CallLog, CustomerCapError, LLMUnavailableError, Router
from app.research import analyze, prompts
from app.research.analyze import MAX_CLAIMS, MAX_PAGES, PAGE_CHARS, Doc
from app.research.pipeline import MAX_LINK_CHECKS, check_profile_url, same_site
from app.research.search import SearchCall, WebSearch
from app.research.website import resolve_website
from app.social.discovery import contact_pages, score_candidates, sightings_from_page
from tests.eval.golden import GoldenCompany
from tests.eval.scoring import FoundClaim


@dataclass
class Tools:
    fetcher: PageFetcher
    crawl_fetcher: PageFetcher  # crawl4ai when CRAWLER_BACKEND=crawl4ai, else `fetcher`
    search: WebSearch | None
    llm: Router | None


@dataclass
class CompanyRun:
    company: GoldenCompany
    outcome: str  # confirmed / review / rejected / missing
    website: str | None
    confidence: float
    pages: int = 0
    social: list[str] = field(default_factory=list[str])  # accepted company profiles
    social_review: list[str] = field(default_factory=list[str])  # left for a person
    claims: list[FoundClaim] = field(default_factory=list[FoundClaim])
    llm_calls: list[CallLog] = field(default_factory=list[CallLog])
    searches: list[SearchCall] = field(default_factory=list[SearchCall])
    gaps: list[str] = field(default_factory=list[str])
    seconds: float = 0.0

    @property
    def search_cost_inr(self) -> Decimal:
        return sum((c.cost_inr for c in self.searches), Decimal(0))

    @property
    def llm_cost_inr(self) -> Decimal:
        return sum((c.cost_inr for c in self.llm_calls), Decimal(0))


def run_company(
    company: GoldenCompany, tools: Tools, settings: Settings, *, crawl_supplied: bool = False
) -> CompanyRun:
    """One company end to end, as the worker does it. With `crawl_supplied` the website on file
    is crawled even when it is left for Review, so facts are scored apart from website scoring
    (the website verdict is still reported as resolved)."""
    started = time.monotonic()
    data = company.research_input()
    result = resolve_website(
        data,
        tools.fetcher,
        confirm_threshold=settings.website_confirm_threshold,
        review_floor=settings.website_review_floor,
        search=tools.search,
        terms=settings.search_trade_terms,
    )
    run = CompanyRun(company, result.outcome, result.url, result.confidence)
    run.searches = [prior for call in result.searches for prior in (*call.prior, call)]
    if result.gap:
        run.gaps.append(result.gap)
    crawl = result.outcome == "confirmed" or (
        crawl_supplied and result.outcome == "review" and result.source == "supplied"
    )
    if crawl and result.url and result.page is not None:
        home = result.page
        pages = crawl_site(
            tools.crawl_fetcher, result.url, max_pages=settings.crawl_max_pages, first=home
        )
        run.pages = len(pages)
        _social(run, tools.fetcher, home, pages, data.company_key, data.business_domain)
        _analyze(run, tools.llm, settings, _docs(pages, result.url))
    run.seconds = round(time.monotonic() - started, 2)
    return run


def _social(
    run: CompanyRun,
    fetcher: PageFetcher,
    home: FetchResult,
    pages: list[CrawledPage],
    company_key: str | None,
    domain: str | None,
) -> None:
    """social_step: profiles linked from the homepage and up to two contact pages."""
    crawled = {normalize_url(p.page.final_url): p for p in pages}
    facts = extract(home.text(), home.final_url)
    sightings = sightings_from_page(facts, home.final_url, "home")
    for url in contact_pages(facts, home.final_url):
        seen = crawled.get(normalize_url(url))
        if seen is not None:
            page = seen.page
        else:
            try:
                page = fetcher.fetch(url)
            except FetchError:
                continue
        if page.status >= 400:
            continue
        sightings += sightings_from_page(
            extract(page.text(), page.final_url), page.final_url, "contact"
        )
    checked = 0
    for candidate in score_candidates(sightings, company_key=company_key, domain=domain):
        status = candidate.status
        if candidate.ref.personal or status == "rejected":
            continue
        if checked < MAX_LINK_CHECKS:
            checked += 1
            if check_profile_url(fetcher, candidate.ref.url) is False:
                status = "review"  # a dead link waits for a person
        (run.social if status == "accepted" else run.social_review).append(candidate.ref.url)


def _docs(pages: list[CrawledPage], site: str) -> list[Doc]:
    """load_docs over the crawled pages: homepage first, then the most useful pages."""
    home = normalize_url(site)
    ordered = sorted(
        pages,
        key=lambda p: (normalize_url(p.page.final_url) != home, -crawl_priority(p.page.final_url)),
    )
    docs: list[Doc] = []
    seen: set[str] = set()
    for crawled in ordered:
        page, text = crawled.page, crawled.facts.text
        if page.final_url in seen or not text or page.status >= 400:
            continue
        if not same_site(page.final_url, site):
            continue
        seen.add(page.final_url)
        docs.append(
            Doc(f"S{len(seen)}", "page", len(seen), text[:PAGE_CHARS], page.final_url, None)
        )
        if len(seen) >= MAX_PAGES:
            break
    return docs


def _analyze(run: CompanyRun, llm: Router | None, settings: Settings, docs: list[Doc]) -> None:
    """analyze_step without the database: the claims it would store, and its model calls."""
    if llm is None:
        run.gaps.append("Analysis skipped: no language model is configured")
        return
    if not docs:
        run.gaps.append("Nothing to analyze: no website text was collected")
        return
    budget = Budget(
        customer_left_inr=settings.per_customer_cap_inr - run.search_cost_inr,
        month_left_inr=None,
    )
    sink = run.llm_calls.append
    by_id = {d.id: d for d in docs}
    rendered = analyze._render(docs, settings.llm_max_input_chars)  # pyright: ignore[reportPrivateUsage]
    try:
        extracted = llm.run(
            "extract",
            system=prompts.EXTRACT_SYSTEM,
            content=[{"type": "text", "text": rendered}],
            output=prompts.ExtractionOut,
            prompt_version=prompts.EXTRACT_VERSION,
            budget=budget,
            sink=sink,
        )
        checked = analyze._check_quotes(  # pyright: ignore[reportPrivateUsage]
            extracted.claims[:MAX_CLAIMS], by_id, run.company.company_name
        )
        try:
            analyze._verify(llm, checked, budget, sink)  # pyright: ignore[reportPrivateUsage]
        except (LLMUnavailableError, CustomerCapError):
            for claim in checked:
                claim.status = "unverified"
            run.gaps.append("Analysis failed: claims could not be verified and stay unverified")
        for item in checked:
            run.claims.append(
                FoundClaim(
                    field=item.out.field,
                    text=item.out.text,
                    status=item.status if item.has_valid_quote else "unverified",
                    quotes=tuple(quote for _doc, quote, found in item.quotes if found),
                )
            )
    except CustomerCapError:
        run.gaps.append("Per-customer cost cap reached; analysis is incomplete")
    except LLMUnavailableError:
        run.gaps.append("Analysis failed: the language model did not return a usable answer")
