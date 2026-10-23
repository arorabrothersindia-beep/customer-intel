"""Research pipeline steps. Each step persists its results before the run records it as done,
so a crashed or paused run resumes after its last completed step."""

import datetime as dt
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy.orm import Session

from app.config import Settings
from app.crawl.fetcher import PageFetcher
from app.models import Customer, ResearchRun, RunStatus, Source
from app.research.inputs import ResearchInput
from app.research.website import resolve_website

WEBSITE_ADAPTER = "website:1"


@dataclass
class StepContext:
    db: Session
    run: ResearchRun
    customer: Customer
    fetcher: PageFetcher
    settings: Settings


@dataclass
class StepResult:
    """`stop_with` ends the run early with that status (e.g. review); None continues."""

    stop_with: RunStatus | None = None
    cost_inr: Decimal = Decimal(0)
    gaps: list[str] = field(default_factory=list[str])


Step = tuple[str, Callable[[StepContext], StepResult]]


def website_step(ctx: StepContext) -> StepResult:
    customer = ctx.customer
    if customer.website_status in ("confirmed", "rejected") and customer.website_source == "manual":
        return StepResult()  # a lead already decided; never overwrite a human decision
    result = resolve_website(
        ResearchInput.from_customer(customer),
        ctx.fetcher,
        confirm_threshold=ctx.settings.website_confirm_threshold,
    )
    if result.page is not None:
        page = result.page
        title = result.facts.title if result.facts and result.facts.title else None
        ctx.db.add(
            Source(
                tenant_id=customer.tenant_id,
                customer_id=customer.id,
                run_id=ctx.run.id,
                url=page.url[:2048],
                final_url=page.final_url[:2048],
                fetched_at=dt.datetime.now(dt.UTC),
                http_status=page.status,
                content_type=(page.content_type or "")[:100] or None,
                content_hash=hashlib.sha256(page.body).hexdigest(),
                raw=page.body,
                title=title[:500] if title else None,
                text=result.facts.text if result.facts else None,
                adapter=WEBSITE_ADAPTER,
            )
        )
    customer.website_status = result.outcome
    customer.resolved_website = result.url
    customer.website_confidence = result.confidence
    customer.website_source = result.source
    customer.website_signals = {**result.signals, "attempts": result.attempts}
    gaps = [result.gap] if result.gap else []
    if result.outcome in ("review", "missing"):
        return StepResult(stop_with="review", gaps=gaps)
    if result.outcome == "rejected":
        return StepResult(stop_with="partial", gaps=gaps or ["No website confirmed"])
    return StepResult(gaps=gaps)


# Later milestones append social discovery, collection, analysis and reporting steps.
DEFAULT_STEPS: list[Step] = [("website", website_step)]
