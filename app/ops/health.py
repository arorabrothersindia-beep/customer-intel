"""Health figures for the admin page and the worker probe.

Call ledgers (provider_calls, llm_calls, run_steps) are tenant-scoped, so a tenant session
sees its own error rates; heartbeats and alerts are operational and shared.
"""

import datetime as dt
import uuid
from dataclasses import dataclass, field

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    Alert,
    Customer,
    IntegrityCheck,
    LLMCall,
    ProviderCall,
    ResearchRun,
    RunStep,
    WorkerHeartbeat,
)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def beat(db: Session, *, worker_id: str, started_at: dt.datetime, threads: int) -> None:
    now = _now()
    stmt = insert(WorkerHeartbeat).values(
        worker_id=worker_id, started_at=started_at, last_beat_at=now, threads=threads
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[WorkerHeartbeat.worker_id], set_={"last_beat_at": now}
        )
    )
    # Forget workers silent for a day (restarts get a new id).
    db.execute(
        delete(WorkerHeartbeat).where(WorkerHeartbeat.last_beat_at < now - dt.timedelta(days=1))
    )
    db.commit()


def live_workers(db: Session, settings: Settings) -> list[WorkerHeartbeat]:
    since = _now() - dt.timedelta(seconds=settings.worker_stale_seconds)
    return list(
        db.scalars(
            select(WorkerHeartbeat)
            .where(WorkerHeartbeat.last_beat_at >= since)
            .order_by(WorkerHeartbeat.worker_id)
        )
    )


@dataclass(frozen=True, slots=True)
class Rate:
    name: str
    calls: int
    errors: int

    @property
    def ratio(self) -> float:
        return self.errors / self.calls if self.calls else 0.0


@dataclass(frozen=True, slots=True)
class FailedStep:
    run_id: uuid.UUID
    customer: str
    step: str
    error_kind: str | None
    at: dt.datetime


@dataclass(frozen=True, slots=True)
class StepStats:
    step: str
    runs: int
    failed: int
    avg_ms: int


@dataclass
class Snapshot:
    workers: list[WorkerHeartbeat]
    queued: int
    running: int
    stale_leases: int
    providers: list[Rate] = field(default_factory=list[Rate])
    models: list[Rate] = field(default_factory=list[Rate])
    steps: list[StepStats] = field(default_factory=list[StepStats])
    failed_steps: list[FailedStep] = field(default_factory=list[FailedStep])
    alerts: list[Alert] = field(default_factory=list[Alert])
    integrity: dict[str, dict[str, int]] = field(default_factory=dict[str, dict[str, int]])


AI_DOWN_AFTER = 3  # this many AI calls in a row without an answer


def ai_down(db: Session, tenant_id: uuid.UUID) -> bool:
    """The last few calls to the AI service, this past week, all failed: a key that is no
    longer accepted, or an outage (D123). The local model answering does not count as up."""
    week = dt.datetime.now(dt.UTC) - dt.timedelta(days=7)
    last = db.scalars(
        select(LLMCall.status)
        .where(
            LLMCall.tenant_id == tenant_id,
            LLMCall.provider == "anthropic",
            LLMCall.created_at >= week,
        )
        .order_by(LLMCall.created_at.desc())
        .limit(AI_DOWN_AFTER)
    ).all()
    return len(last) == AI_DOWN_AFTER and all(status == "error" for status in last)


def provider_rates(db: Session, since: dt.datetime) -> list[Rate]:
    errors = func.count().filter(ProviderCall.status != "ok")
    rows = db.execute(
        select(ProviderCall.platform, ProviderCall.adapter, func.count(), errors)
        .where(ProviderCall.created_at >= since)
        .group_by(ProviderCall.platform, ProviderCall.adapter)
        .order_by(ProviderCall.platform, ProviderCall.adapter)
    ).all()
    return [Rate(f"{platform} / {adapter}", calls, errs) for platform, adapter, calls, errs in rows]


def model_rates(db: Session, since: dt.datetime) -> list[Rate]:
    errors = func.count().filter(LLMCall.status == "error")
    rows = db.execute(
        select(LLMCall.model, func.count(), errors)
        .where(LLMCall.created_at >= since)
        .group_by(LLMCall.model)
        .order_by(LLMCall.model)
    ).all()
    return [Rate(model, calls, errs) for model, calls, errs in rows]


def snapshot(db: Session, settings: Settings, *, hours: int = 24) -> Snapshot:
    now = _now()
    since = now - dt.timedelta(hours=hours)
    counts = dict(
        db.execute(
            select(ResearchRun.status, func.count())
            .where(ResearchRun.status.in_(("queued", "running")))
            .group_by(ResearchRun.status)
        ).all()
    )
    stale = (
        db.scalar(
            select(func.count())
            .select_from(ResearchRun)
            .where(ResearchRun.status == "running", ResearchRun.lease_until < now)
        )
        or 0
    )
    step_rows = db.execute(
        select(
            RunStep.step,
            func.count(),
            func.count().filter(RunStep.outcome == "failed"),
            func.avg(case((RunStep.outcome != "failed", RunStep.duration_ms))),
        )
        .where(RunStep.started_at >= since)
        .group_by(RunStep.step)
        .order_by(RunStep.step)
    ).all()
    failed_rows = db.execute(
        select(RunStep.run_id, Customer.company_name, RunStep.step, RunStep.error_kind)
        .add_columns(RunStep.started_at)
        .join(Customer, Customer.id == RunStep.customer_id)
        .where(RunStep.outcome == "failed", RunStep.started_at >= since)
        .order_by(RunStep.started_at.desc())
        .limit(20)
    ).all()
    integrity: dict[str, dict[str, int]] = {}
    for kind, outcome, n in db.execute(
        select(IntegrityCheck.kind, IntegrityCheck.outcome, func.count())
        .where(IntegrityCheck.checked_at >= now - dt.timedelta(days=7))
        .group_by(IntegrityCheck.kind, IntegrityCheck.outcome)
    ).all():
        integrity.setdefault(kind, {})[outcome] = n
    return Snapshot(
        workers=live_workers(db, settings),
        queued=counts.get("queued", 0),
        running=counts.get("running", 0),
        stale_leases=stale,
        providers=provider_rates(db, since),
        models=model_rates(db, since),
        steps=[StepStats(s, n, f, int(avg or 0)) for s, n, f, avg in step_rows],
        failed_steps=[FailedStep(r, c or "(no name)", s, e, at) for r, c, s, e, at in failed_rows],
        integrity=integrity,
        alerts=list(
            db.scalars(
                select(Alert).where(Alert.resolved_at.is_(None)).order_by(Alert.first_seen_at)
            )
        ),
    )
