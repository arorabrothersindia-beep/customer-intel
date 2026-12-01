"""Postgres-backed job queue for research runs (FR-18).

research_runs rows are the queue. Workers claim with FOR UPDATE SKIP LOCKED and hold a
lease; a run whose lease expires (worker crashed) is reclaimed and resumes after its last
completed step. Batch controls (pause, resume, cancel, budget cap) are checked between steps.
"""

import datetime as dt
import logging
import threading
import time
import uuid
from collections import Counter
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from decimal import Decimal

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app import audit
from app.config import Settings, get_settings
from app.crawl.fetcher import PageFetcher
from app.db.session import system_session, tenant_session
from app.fmt import inr
from app.llm.router import AwaitingBatchError, BudgetExhaustedError, Router
from app.models import (
    Customer,
    ImportBatch,
    LLMBatchItem,
    LLMCall,
    ProviderCall,
    Report,
    ResearchRun,
    ResearchStatus,
    RunStep,
    SocialAccount,
    StepOutcome,
    Tenant,
)
from app.research.budget import PENDING, check_month
from app.research.pipeline import Step, StepContext
from app.research.steps import DEFAULT_STEPS
from app.sources.base import Adapter

log = logging.getLogger(__name__)

TERMINAL = ("done", "partial", "review", "failed", "cancelled")


def customer_run_counts(
    db: Session, batch_id: uuid.UUID | None = None
) -> dict[uuid.UUID, Counter[str]]:
    """Per list, how many customers' latest runs are in each status: customers, not runs
    (D81). "Research selected", refreshes and rewrites add or reuse runs, and counting runs
    showed "161 of 161" on a 114-customer list. A customer moved by a re-upload counts under
    the list it belongs to now; merged duplicates are not counted."""
    conds = [Customer.status != "merged"]
    if batch_id is not None:
        conds.append(Customer.batch_id == batch_id)
    latest = (
        select(Customer.batch_id, ResearchRun.status)
        .join(Customer, Customer.id == ResearchRun.customer_id)
        .where(*conds)
        .ext(distinct_on(ResearchRun.customer_id))
        .order_by(ResearchRun.customer_id, ResearchRun.created_at.desc())
        .subquery()
    )
    counts: dict[uuid.UUID, Counter[str]] = {}
    for list_id, status, n in db.execute(
        select(latest.c.batch_id, latest.c.status, func.count()).group_by(
            latest.c.batch_id, latest.c.status
        )
    ).all():
        counts.setdefault(list_id, Counter())[status] = n
    return counts


class BatchControlError(ValueError):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


# --- batch controls (called from the web app, inside a tenant session) -------------------


def start_research(
    db: Session,
    *,
    batch: ImportBatch,
    budget_cap_inr: Decimal | None,
    user_id: uuid.UUID,
    ip: str | None,
) -> int:
    """Queue a run for every researchable customer without an active or finished run."""
    # Lock the list first (audit M3): a double click or a second tab waits here, then finds
    # research already running instead of queueing every customer twice.
    db.refresh(batch, with_for_update=True)
    if batch.status != "imported":
        raise BatchControlError("Import the file before starting research")
    if batch.research_status == "running":
        raise BatchControlError("Research is already running")
    has_run = select(ResearchRun.customer_id).where(
        ResearchRun.batch_id == batch.id, ResearchRun.status != "cancelled"
    )
    busy = select(ResearchRun.customer_id).where(ResearchRun.status.in_(("queued", "running")))
    # A re-upload moves researched customers to the new list (audit M10): those with a briefing
    # are not paid for again, unless the new file changed their website (it is unresolved now).
    briefed = (
        select(Report.customer_id)
        .join(Customer, Customer.id == Report.customer_id)
        .where(Customer.website_status != "unresolved")
    )
    customers = _allowed(
        db,
        db.scalars(
            select(Customer).where(
                Customer.batch_id == batch.id,
                Customer.status == "ready",
                Customer.suppressed.is_(False),
                Customer.id.not_in(has_run),
                Customer.id.not_in(busy),
                Customer.id.not_in(briefed),
            )
        ).all(),
        user_id,
        ip,
    )
    db.add_all(
        ResearchRun(tenant_id=batch.tenant_id, customer_id=c.id, batch_id=batch.id)
        for c in customers
    )
    batch.budget_cap_inr = budget_cap_inr
    batch.research_status = "running"
    batch.research_note = None
    audit.record(
        db,
        tenant_id=batch.tenant_id,
        user_id=user_id,
        action="research.started",
        target=str(batch.id),
        ip=ip,
        details={"queued": len(customers), "budget_cap_inr": str(budget_cap_inr)},
    )
    return len(customers)


def _allowed(
    db: Session, customers: Sequence[Customer], user_id: uuid.UUID, ip: str | None
) -> list[Customer]:
    """Companies always; individuals only with RESEARCH_INDIVIDUALS on, each one audit-logged."""
    if get_settings().research_individuals:
        for c in customers:
            if c.kind == "individual":
                audit.record(db, tenant_id=c.tenant_id, user_id=user_id,
                             action="research.individual", target=str(c.id), ip=ip)  # fmt: skip
        return list(customers)
    return [c for c in customers if c.kind != "individual"]


def queue_customers(
    db: Session, *, customers: Sequence[Customer], user_id: uuid.UUID, ip: str | None
) -> int:
    """Research these customers again from the start (retry, or "Research selected").

    Skips customers that can't be researched or already have a run in progress. Lists they
    belong to switch to running so the worker picks them up.
    """
    ids = [c.id for c in customers]
    # Lock these customers (audit M3): two "Research selected" clicks queue each one once.
    db.execute(select(Customer.id).where(Customer.id.in_(ids)).with_for_update())
    busy = set(
        db.scalars(
            select(ResearchRun.customer_id).where(
                ResearchRun.customer_id.in_(ids), ResearchRun.status.in_(("queued", "running"))
            )
        )
    )
    eligible = _allowed(
        db,
        [c for c in customers if c.status == "ready" and not c.suppressed and c.id not in busy],
        user_id,
        ip,
    )
    for c in eligible:
        db.add(ResearchRun(tenant_id=c.tenant_id, customer_id=c.id, batch_id=c.batch_id))
    for batch_id in {c.batch_id for c in eligible}:
        batch = db.get(ImportBatch, batch_id)
        if batch is not None and batch.research_status != "paused":
            batch.research_status = "running"
            batch.research_note = None
    if eligible:
        audit.record(
            db,
            tenant_id=eligible[0].tenant_id,
            user_id=user_id,
            action="research.queued_selected",
            ip=ip,
            details={"queued": len(eligible), "skipped": len(customers) - len(eligible)},
        )
    return len(eligible)


def failed_customers(db: Session, batch: ImportBatch) -> list[Customer]:
    """Customers in a list whose most recent research run failed."""
    latest = (
        select(ResearchRun.customer_id, func.max(ResearchRun.created_at).label("at"))
        .where(ResearchRun.batch_id == batch.id)
        .group_by(ResearchRun.customer_id)
        .subquery()
    )
    return list(
        db.scalars(
            select(Customer)
            .join(latest, latest.c.customer_id == Customer.id)
            .join(
                ResearchRun,
                (ResearchRun.customer_id == Customer.id) & (ResearchRun.created_at == latest.c.at),
            )
            .where(ResearchRun.status == "failed")
        )
    )


def set_research_status(
    db: Session,
    *,
    batch: ImportBatch,
    action: str,
    user_id: uuid.UUID,
    ip: str | None,
    new_cap: Decimal | None = None,
) -> None:
    """Pause, resume or cancel. Resuming may raise the list's spending limit at the same time."""
    allowed: dict[str, tuple[set[ResearchStatus], ResearchStatus]] = {
        "pause": ({"running"}, "paused"),
        "resume": ({"paused"}, "running"),
        "cancel": ({"running", "paused"}, "cancelled"),
    }
    if action not in allowed:
        raise BatchControlError("Unknown action")
    sources, target = allowed[action]
    if batch.research_status not in sources:
        raise BatchControlError(f"Cannot {action} research that is {batch.research_status}")
    if action == "resume" and new_cap is not None:
        spent = batch_spent(db, batch)
        if new_cap <= spent:
            raise BatchControlError(f"Set a limit above the {inr(spent)} already spent")
        audit.record(
            db,
            tenant_id=batch.tenant_id,
            user_id=user_id,
            action="research.cap_raised",
            target=str(batch.id),
            ip=ip,
            details={"from": str(batch.budget_cap_inr), "to": str(new_cap)},
        )
        batch.budget_cap_inr = new_cap
    if action == "resume" and _budget_exhausted(db, batch):
        raise BatchControlError("The spending limit is reached; raise it to resume")
    batch.research_status = target
    batch.research_note = None
    if action == "cancel":
        db.execute(
            update(ResearchRun)
            .where(ResearchRun.batch_id == batch.id, ResearchRun.status == "queued")
            .values(status="cancelled", finished_at=_now())
        )
    audit.record(
        db,
        tenant_id=batch.tenant_id,
        user_id=user_id,
        action=f"research.{target}",
        target=str(batch.id),
        ip=ip,
    )


def batch_spent(db: Session, batch: ImportBatch) -> Decimal:
    """Charged spend plus the estimate of batched requests not yet charged (audit H4)."""
    spent = db.scalar(
        select(func.coalesce(func.sum(ResearchRun.cost_inr), 0)).where(
            ResearchRun.batch_id == batch.id
        )
    )
    waiting = db.scalar(
        select(func.coalesce(func.sum(LLMBatchItem.estimate_inr), 0))
        .join(ResearchRun, ResearchRun.id == LLMBatchItem.run_id)
        .where(
            ResearchRun.batch_id == batch.id,
            LLMBatchItem.charged.is_(False),
            LLMBatchItem.status.in_(PENDING),
        )
    )
    return Decimal(spent or 0) + Decimal(waiting or 0)


def list_spend(db: Session, batch_id: uuid.UUID) -> Decimal:
    """What researching this list's customers cost, wherever each run began: a re-upload moves
    customers to the new list while their runs keep the old one (audit H5). The list's spending
    limit (`batch_spent`) still counts this list's own runs."""
    spent = db.scalar(
        select(func.coalesce(func.sum(ResearchRun.cost_inr), 0))
        .join(Customer, Customer.id == ResearchRun.customer_id)
        .where(Customer.batch_id == batch_id)
    )
    return Decimal(spent or 0)


def _budget_exhausted(db: Session, batch: ImportBatch) -> bool:
    if batch.budget_cap_inr is None:
        return False
    return batch_spent(db, batch) >= batch.budget_cap_inr


def _latest_run(db: Session, customer_id: uuid.UUID) -> ResearchRun | None:
    return db.scalar(
        select(ResearchRun)
        .where(ResearchRun.customer_id == customer_id)
        .order_by(ResearchRun.created_at.desc())
        .limit(1)
    )


def _set_step_gaps(run: ResearchRun, step: str, gaps: Sequence[str]) -> None:
    """Record what `step` could not cover, replacing what an earlier pass of it said.

    Gaps are kept per step ("by_step"), and "items" is their concatenation for readers: a
    re-run of a step must not keep its old messages (Finn's run showed "Pitch failed" next to
    a pitch that a later pass had written)."""
    by_step: dict[str, list[str]] = dict(run.gaps.get("by_step") or {})
    by_step[step] = list(dict.fromkeys(gaps))
    run.gaps = {"items": [g for items in by_step.values() for g in items], "by_step": by_step}


def _forget_gaps_after(run: ResearchRun, step: str) -> None:
    """A new pass redoes every step after `step`: drop what those steps said last time.
    Gaps written before they were kept per step cannot be told apart, so they all go."""
    names = [name for name, _ in DEFAULT_STEPS]
    by_step: dict[str, list[str]] | None = run.gaps.get("by_step")
    if by_step is None or step not in names:
        run.gaps = {}
        return
    keep = set(names[: names.index(step) + 1])
    kept = {name: items for name, items in by_step.items() if name in keep}
    run.gaps = {"items": [g for items in kept.values() for g in items], "by_step": kept}


def _rerun_from(
    db: Session,
    *,
    customer: Customer,
    after_step: str,
    action: str,
    user_id: uuid.UUID | None,  # None: the worker's own schedule
    ip: str | None,
) -> bool:
    """Requeue the customer's latest run to continue after `after_step`.

    Returns False when there is no run, or the latest one is still queued or running: an
    older finished run is never revived next to it (two runs of one customer would both
    write a report with the same version).
    """
    run = _latest_run(db, customer.id)
    if run is None or run.status not in TERMINAL or run.status == "cancelled":
        return False
    run.status = "queued"
    run.step = after_step
    _forget_gaps_after(run, after_step)
    run.attempts = 0
    run.error = None  # a new pass: the last pass's error no longer describes the run
    run.pass_base_inr = run.cost_inr  # a new pass: the per-customer cap starts again
    run.next_attempt_at = _now()
    run.finished_at = None
    batch = db.get(ImportBatch, run.batch_id)
    # A cancelled list has no other queued runs left (cancelling cancelled them), so waking it
    # runs only this one; left cancelled, the run would sit queued while the page said
    # "rewriting". A paused list stays paused: resuming it picks this run up.
    if batch is not None and batch.research_status in ("done", "idle", "cancelled"):
        batch.research_status = "running"
    audit.record(
        db, tenant_id=customer.tenant_id, user_id=user_id, action=action,
        target=str(customer.id), ip=ip,
    )  # fmt: skip
    return True


def refresh_social(db: Session, *, customer: Customer, user_id: uuid.UUID, ip: str | None) -> bool:
    """FR-22 manual refresh: bypass the 30-day cache, re-collect, re-analyze, re-report."""
    db.execute(
        update(SocialAccount)
        .where(SocialAccount.customer_id == customer.id)
        .values(collected_at=None)
    )
    return _rerun_from(
        db, customer=customer, after_step="social", action="research.refresh_social",
        user_id=user_id, ip=ip,
    )  # fmt: skip


def fetch_latest(db: Session, *, customer: Customer, user_id: uuid.UUID, ip: str | None) -> bool:
    """Fetch Latest Details (D117): crawl their website again and redo everything after it,
    social profiles included (their 30-day cache is skipped, as for a manual social refresh).
    The pass ends in a new snapshot, so what changed shows on the company's Changes tab. False
    while their research is queued or running, or when they were never researched."""
    run = _latest_run(db, customer.id)
    if run is None or run.status not in TERMINAL or run.status == "cancelled":
        return False
    db.execute(
        update(SocialAccount)
        .where(SocialAccount.customer_id == customer.id)
        .values(collected_at=None)
    )
    return _rerun_from(
        db, customer=customer, after_step="website", action="research.fetch_latest",
        user_id=user_id, ip=ip,
    )  # fmt: skip


def research_busy(db: Session, customer_id: uuid.UUID) -> bool:
    """Their latest research is queued or running: a new pass would race it."""
    run = _latest_run(db, customer_id)
    return run is not None and run.status in ("queued", "running")


def requeue_after_profile(
    db: Session, *, customer: Customer, user_id: uuid.UUID, ip: str | None
) -> bool:
    """A lead accepted a profile in Review: collect it, then analysis and the briefing again.
    Unchanged inputs reuse the earlier analysis and pitch, so a profile with no posts to read
    costs nothing (Finn accepted 11 profiles and no briefing changed: nothing reran)."""
    return rerun_after_social(
        db, customer=customer, action="research.after_profile", user_id=user_id, ip=ip
    )


def rerun_after_social(
    db: Session, *, customer: Customer, action: str, user_id: uuid.UUID | None, ip: str | None
) -> bool:
    """Collect the accepted profiles again (what is older than the cache), then analysis and
    the briefing: after a profile decision, and for the monthly refresh."""
    return _rerun_from(
        db, customer=customer, after_step="social", action=action, user_id=user_id, ip=ip
    )


def regenerate_report(
    db: Session, *, customer: Customer, user_id: uuid.UUID, ip: str | None
) -> bool:
    """Rewrite opportunities and pitch (e.g. after a product profile change) from the
    existing claims; no new collection or extraction cost."""
    return _rerun_from(
        db, customer=customer, after_step="analyze", action="report.regenerate",
        user_id=user_id, ip=ip,
    )  # fmt: skip


def requeue_after_review(db: Session, *, customer: Customer) -> None:
    """A lead resolved the review item: continue that customer's run after its last step."""
    run = _latest_run(db, customer.id)
    if run is None or run.status not in ("review", "partial"):
        return  # nothing waiting, or a newer run is already on its way
    run.status = "queued"
    # Everything after the website step uses the site: a run that finished from ERP facts
    # alone redoes crawl, social, analysis and the report with the confirmed site.
    run.step = "website"
    _forget_gaps_after(run, "website")
    # A new pass (robust-2): its attempts start again, or a few re-decisions on one customer
    # end in "Gave up after repeated failures" without running.
    run.attempts = 0
    run.error = None
    run.pass_base_inr = run.cost_inr  # a new pass: the per-customer cap starts again
    run.next_attempt_at = _now()
    run.finished_at = None
    batch = db.get(ImportBatch, run.batch_id)
    # A finished batch wakes up for this one run; paused or cancelled batches stay as they are.
    if batch is not None and batch.research_status == "done":
        batch.research_status = "running"


# --- worker side (system sessions: a worker serves every tenant) -------------------------


def claim_next(worker_id: str, settings: Settings) -> uuid.UUID | None:
    now = _now()
    with system_session() as db:
        run = db.scalar(
            select(ResearchRun)
            .join(ImportBatch, ImportBatch.id == ResearchRun.batch_id)
            .where(
                ImportBatch.research_status == "running",
                or_(
                    (ResearchRun.status == "queued") & (ResearchRun.next_attempt_at <= now),
                    (ResearchRun.status == "running") & (ResearchRun.lease_until < now),
                ),
            )
            .order_by(ResearchRun.next_attempt_at)
            .limit(1)
            .with_for_update(skip_locked=True, of=ResearchRun)
        )
        if run is None:
            return None
        run.attempts += 1
        if run.attempts > settings.run_max_attempts:
            run.status = "failed"
            run.error = run.error or "Gave up after repeated failures"
            run.finished_at = now
            run.locked_by = None
            db.commit()
            _finish_batch_if_complete(run.batch_id)
            return None
        run.status = "running"
        run.locked_by = worker_id
        run.lease_until = now + dt.timedelta(seconds=settings.run_lease_seconds)
        run.started_at = run.started_at or now
        db.commit()
        return run.id


@contextmanager
def _lease_kept(run_id: uuid.UUID, worker_id: str, settings: Settings) -> Generator[None]:
    """Renew this worker's lease on the run while a step is working on it.

    The lease used to be renewed only between steps, so a step longer than the lease (a slow
    local model call took 25 minutes) let a second thread claim the same run and both wrote a
    report with the same version. A small thread now extends it every third of the lease.
    """
    done = threading.Event()
    every = max(settings.run_lease_seconds / 3, 1.0)

    def renew() -> None:
        while not done.wait(every):
            try:
                with system_session() as db:
                    db.execute(
                        update(ResearchRun)
                        .where(ResearchRun.id == run_id, ResearchRun.locked_by == worker_id)
                        .values(
                            lease_until=_now() + dt.timedelta(seconds=settings.run_lease_seconds)
                        )
                    )
                    db.commit()
            except Exception:  # a database blip: try again at the next tick
                log.warning("could not renew the lease on run %s", run_id)

    thread = threading.Thread(target=renew, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=5)


def process_run(
    run_id: uuid.UUID,
    *,
    worker_id: str,
    fetcher: PageFetcher,
    settings: Settings,
    steps: Sequence[Step] = DEFAULT_STEPS,
    sources: dict[str, list[Adapter]] | None = None,
    llm: Router | None = None,
) -> None:
    with system_session() as db:
        tenant_id = db.scalar(select(ResearchRun.tenant_id).where(ResearchRun.id == run_id))
    if tenant_id is None:
        return
    with tenant_session(tenant_id) as db, _lease_kept(run_id, worker_id, settings):
        run = db.get(ResearchRun, run_id)
        if run is None or run.locked_by != worker_id:
            return
        try:
            _run_steps(
                db,
                run,
                worker_id=worker_id,
                fetcher=fetcher,
                settings=settings,
                steps=steps,
                sources=sources or {},
                llm=llm,
            )
        except Exception as exc:
            db.rollback()
            _record_failure(db, run_id, exc, settings)
    _finish_batch_if_complete_for(run_id)


def _run_steps(
    db: Session,
    run: ResearchRun,
    *,
    worker_id: str,
    fetcher: PageFetcher,
    settings: Settings,
    steps: Sequence[Step],
    sources: dict[str, list[Adapter]],
    llm: Router | None,
) -> None:
    names = [name for name, _ in steps]
    start = names.index(run.step) + 1 if run.step in names else 0
    customer = db.get(Customer, run.customer_id)
    batch = db.get(ImportBatch, run.batch_id)
    if customer is None or batch is None:
        run.status = "failed"
        run.error = "Customer or batch no longer exists"
        _release(run)
        db.commit()
        return

    for name, func_ in steps[start:]:
        db.refresh(batch)
        db.refresh(customer)  # merged or suppressed by a lead while this run was working
        if batch.research_status == "paused":
            run.status = "queued"
            run.attempts = max(run.attempts - 1, 0)  # a pause is not a failed attempt
            _release(run)
            db.commit()
            return
        if (
            batch.research_status == "cancelled"
            or customer.suppressed
            or customer.status == "merged"
        ):
            run.status = "cancelled"
            run.finished_at = _now()
            _release(run)
            db.commit()
            return
        if _budget_exhausted(db, batch):
            _pause_for_budget(
                db, run, batch, f"Spending limit of {inr(batch.budget_cap_inr, 0)} reached"
            )
            return
        tenant = db.get(Tenant, run.tenant_id)
        if tenant is not None and check_month(db, tenant, settings.monthly_budget_warn_ratio):
            _pause_for_budget(
                db, run, batch, f"Monthly budget of {inr(tenant.monthly_budget_inr, 0)} reached"
            )
            return
        db.commit()  # keep a just-raised 80% warning even if the step rolls back

        started, clock = _now(), time.monotonic()
        try:
            result = func_(StepContext(db, run, customer, fetcher, settings, sources, llm))
        except BudgetExhaustedError:
            db.rollback()
            # A call paid before the limit was hit (extract, then verify refused) is still the
            # run's spend: the ledger has it, so the run and list totals must too (audit M9).
            spent = step_spend(db, run.id, started)
            run.cost_inr += spent
            _trace(db, run, name, started, clock, "budget", cost_inr=spent)
            _pause_for_budget(db, run, batch, "Monthly budget reached")
            return
        except AwaitingBatchError:
            # The step's model request is in a Message Batch: try the step again once the
            # poller has the answer (it wakes the run). Not an attempt, not a failure.
            db.rollback()
            spent = step_spend(db, run.id, started)  # answers already read are charged
            run.cost_inr += spent
            _trace(db, run, name, started, clock, "stopped", cost_inr=spent)
            run.status = "queued"
            run.attempts = max(run.attempts - 1, 0)
            run.next_attempt_at = _now() + dt.timedelta(seconds=settings.llm_batch_poll_seconds * 5)
            _release(run)
            db.commit()
            return
        except Exception as exc:
            db.rollback()
            # Paid calls are written to the ledger as they happen; a failed step's spend still
            # counts toward the run, so caps hold and a retry is not a free second try.
            spent = step_spend(db, run.id, started)
            run.cost_inr += spent
            _trace(
                db, run, name, started, clock, "failed", cost_inr=spent,
                error_kind=type(exc).__name__,
            )  # fmt: skip
            db.commit()
            raise
        _trace(
            db,
            run,
            name,
            started,
            clock,
            "ok" if result.stop_with is None else "stopped",
            cost_inr=result.cost_inr,
            gaps=len(result.gaps),
        )
        run.step = name
        run.cost_inr += result.cost_inr
        _set_step_gaps(run, name, result.gaps)
        run.lease_until = _now() + dt.timedelta(seconds=settings.run_lease_seconds)
        if result.stop_with is not None:
            run.status = result.stop_with
            run.finished_at = _now()
            if result.stop_with != "failed":
                run.error = None  # an earlier attempt's error, retried past
            _release(run)
            db.commit()
            return
        db.commit()

    run.status = "partial" if run.gaps.get("items") else "done"
    run.finished_at = _now()
    run.error = None  # an earlier attempt's error, retried past (data-1)
    _release(run)
    db.commit()


def step_spend(db: Session, run_id: uuid.UUID, since: dt.datetime) -> Decimal:
    """Spend the ledger recorded for this run since `since` (LLM and provider calls)."""
    total = Decimal(0)
    for table in (LLMCall, ProviderCall):
        value = db.scalar(
            select(func.coalesce(func.sum(table.cost_inr), 0)).where(
                table.run_id == run_id, table.created_at >= since
            )
        )
        total += Decimal(value or 0)
    return total


def _trace(
    db: Session,
    run: ResearchRun,
    step: str,
    started: dt.datetime,
    clock: float,
    outcome: StepOutcome,
    *,
    cost_inr: Decimal = Decimal(0),
    gaps: int = 0,
    error_kind: str | None = None,
) -> None:
    db.add(
        RunStep(
            tenant_id=run.tenant_id,
            run_id=run.id,
            customer_id=run.customer_id,
            step=step,
            attempt=run.attempts,
            started_at=started,
            duration_ms=int((time.monotonic() - clock) * 1000),
            outcome=outcome,
            cost_inr=cost_inr,
            gaps=gaps,
            error_kind=error_kind,
        )
    )


def _pause_for_budget(db: Session, run: ResearchRun, batch: ImportBatch, note: str) -> None:
    batch.research_status = "paused"
    batch.research_note = note
    run.status = "queued"
    run.attempts = max(run.attempts - 1, 0)  # a pause is not a failed attempt
    _release(run)
    db.commit()


def _release(run: ResearchRun) -> None:
    run.locked_by = None
    run.lease_until = None


def _record_failure(db: Session, run_id: uuid.UUID, exc: Exception, settings: Settings) -> None:
    # Exception text can quote page content; store the type only.
    log.warning("research run %s failed: %s", run_id, type(exc).__name__)
    run = db.get(ResearchRun, run_id)
    if run is None:
        return
    run.error = f"{type(exc).__name__} during step after {run.step or 'start'}"[:500]
    _release(run)
    if run.attempts >= settings.run_max_attempts:
        run.status = "failed"
        run.finished_at = _now()
    else:
        run.status = "queued"
        run.next_attempt_at = _now() + dt.timedelta(seconds=30 * 2 ** (run.attempts - 1))
    db.commit()


def _finish_batch_if_complete_for(run_id: uuid.UUID) -> None:
    with system_session() as db:
        batch_id = db.scalar(select(ResearchRun.batch_id).where(ResearchRun.id == run_id))
    if batch_id is not None:
        _finish_batch_if_complete(batch_id)


def _finish_batch_if_complete(batch_id: uuid.UUID) -> None:
    with system_session() as db:
        open_runs = db.scalar(
            select(func.count())
            .select_from(ResearchRun)
            .where(ResearchRun.batch_id == batch_id, ResearchRun.status.not_in(TERMINAL))
        )
        batch = db.get(ImportBatch, batch_id)
        if batch is not None and open_runs == 0 and batch.research_status == "running":
            batch.research_status = "done"
            db.commit()
