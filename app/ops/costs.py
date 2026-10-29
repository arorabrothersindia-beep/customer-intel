"""Cost and failure figures for the admin Costs page (read-only).

Everything comes from the call ledgers (llm_calls, provider_calls), the step trace
(run_steps) and the queue (research_runs). Through a tenant session each workspace sees
only its own rows; the alert rules call `queue_state` with a system session to see all.
Days are UTC calendar days.
"""

import datetime as dt
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Date, cast, func, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.models import Customer, ImportBatch, LLMCall, ProviderCall, ResearchRun, RunStep


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass(frozen=True, slots=True)
class Usage:
    name: str
    calls: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: Decimal = Decimal(0)

    @property
    def ratio(self) -> float:
        return self.errors / self.calls if self.calls else 0.0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.name,
            self.calls + other.calls,
            self.errors + other.errors,
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cost_inr + other.cost_inr,
        )


@dataclass(frozen=True, slots=True)
class FailedRun:
    run_id: uuid.UUID
    customer: str
    error: str | None  # exception type and step only (app.research.queue), never page text
    attempts: int
    at: dt.datetime | None


@dataclass(frozen=True, slots=True)
class Queue:
    queued: int  # all queued runs, paused lists included
    ready: int  # queued, on a running list and due now: what a worker would pick up next
    running: int
    oldest_ready_at: dt.datetime | None

    def age_minutes(self, now: dt.datetime) -> int | None:
        if self.oldest_ready_at is None:
            return None
        return max(0, int((now - self.oldest_ready_at).total_seconds() // 60))


@dataclass
class CostReport:
    days: int
    now: dt.datetime
    queue: Queue
    total: Usage
    by_day: list[Usage] = field(default_factory=list[Usage])
    by_model: list[Usage] = field(default_factory=list[Usage])
    by_task: list[Usage] = field(default_factory=list[Usage])
    by_source: list[Usage] = field(default_factory=list[Usage])
    by_step: list[Usage] = field(default_factory=list[Usage])
    failed_runs: list[FailedRun] = field(default_factory=list[FailedRun])


def _utc_day(column: InstrumentedAttribute[dt.datetime]) -> ColumnElement[dt.date]:
    return cast(func.timezone("UTC", column), Date)


Key = ColumnElement[Any] | InstrumentedAttribute[Any]


def _llm_by(db: Session, key: Key, since: dt.datetime) -> list[tuple[Any, Usage]]:
    """Model calls grouped by `key`. Errors count as on the Health page (app.ops.health)."""
    rows = db.execute(
        select(
            key,
            func.count(),
            func.count().filter(LLMCall.status == "error"),
            func.coalesce(func.sum(LLMCall.input_tokens), 0),
            func.coalesce(func.sum(LLMCall.output_tokens), 0),
            func.coalesce(func.sum(LLMCall.cost_inr), 0),
        )
        .where(LLMCall.created_at >= since)
        .group_by(key)
        .order_by(func.sum(LLMCall.cost_inr).desc(), key)
    ).all()
    return [
        (k, Usage(str(k), calls, errors, int(tin), int(tout), Decimal(cost)))
        for k, calls, errors, tin, tout, cost in rows
    ]


def _provider_by(
    db: Session, keys: tuple[Key, ...], since: dt.datetime
) -> list[tuple[tuple[Any, ...], Usage]]:
    rows = db.execute(
        select(
            *keys,
            func.count(),
            func.count().filter(ProviderCall.status != "ok"),
            func.coalesce(func.sum(ProviderCall.cost_inr), 0),
        )
        .where(ProviderCall.created_at >= since)
        .group_by(*keys)
        .order_by(func.sum(ProviderCall.cost_inr).desc(), *keys)
    ).all()
    out: list[tuple[tuple[Any, ...], Usage]] = []
    for row in rows:
        k, (calls, errors, cost) = tuple(row[: len(keys)]), row[len(keys) :]
        out.append((k, Usage(" / ".join(map(str, k)), calls, errors, cost_inr=Decimal(cost))))
    return out


def by_day(db: Session, since: dt.datetime) -> list[Usage]:
    """Model and source calls together, one row per UTC day, newest first."""
    days: dict[dt.date, Usage] = dict(_llm_by(db, _utc_day(LLMCall.created_at), since))
    for (day, *_), usage in _provider_by(db, (_utc_day(ProviderCall.created_at),), since):
        days[day] = days[day] + usage if day in days else usage
    return [days[d] for d in sorted(days, reverse=True)]


def by_model(db: Session, since: dt.datetime) -> list[Usage]:
    return [usage for _, usage in _llm_by(db, LLMCall.model, since)]


def by_task(db: Session, since: dt.datetime) -> list[Usage]:
    """Model calls by what they were for (extract, verify, images, pitch)."""
    return [usage for _, usage in _llm_by(db, LLMCall.task, since)]


def by_source(db: Session, since: dt.datetime) -> list[Usage]:
    """Search and social source calls by platform and adapter."""
    keys = (ProviderCall.platform, ProviderCall.adapter)
    return [usage for _, usage in _provider_by(db, keys, since)]


def by_step(db: Session, since: dt.datetime) -> list[Usage]:
    """Pipeline steps: executions, failures and what each step spent."""
    rows = db.execute(
        select(
            RunStep.step,
            func.count(),
            func.count().filter(RunStep.outcome == "failed"),
            func.coalesce(func.sum(RunStep.cost_inr), 0),
        )
        .where(RunStep.started_at >= since)
        .group_by(RunStep.step)
        .order_by(RunStep.step)
    ).all()
    return [Usage(step, n, failed, cost_inr=Decimal(cost)) for step, n, failed, cost in rows]


def queue_state(db: Session, now: dt.datetime) -> Queue:
    """Queue depth and the oldest run a worker could start now (shared with the alert rule)."""
    counts = dict(
        db.execute(
            select(ResearchRun.status, func.count())
            .where(ResearchRun.status.in_(("queued", "running")))
            .group_by(ResearchRun.status)
        ).all()
    )
    ready, oldest = db.execute(
        select(func.count(), func.min(ResearchRun.next_attempt_at))
        .select_from(ResearchRun)
        .join(ImportBatch, ImportBatch.id == ResearchRun.batch_id)
        .where(
            ResearchRun.status == "queued",
            ResearchRun.next_attempt_at <= now,
            ImportBatch.research_status == "running",  # a paused list is not waiting
        )
    ).one()
    return Queue(counts.get("queued", 0), ready, counts.get("running", 0), oldest)


def failed_runs(db: Session, since: dt.datetime, limit: int = 20) -> list[FailedRun]:
    rows = db.execute(
        select(
            ResearchRun.id,
            Customer.company_name,
            ResearchRun.error,
            ResearchRun.attempts,
            ResearchRun.finished_at,
        )
        .join(Customer, Customer.id == ResearchRun.customer_id)
        .where(ResearchRun.status == "failed", ResearchRun.finished_at >= since)
        .order_by(ResearchRun.finished_at.desc())
        .limit(limit)
    ).all()
    return [FailedRun(r, c or "(no name)", e, n, at) for r, c, e, n, at in rows]


def report(db: Session, *, days: int = 30) -> CostReport:
    now = _now()
    since = now - dt.timedelta(days=days)
    daily = by_day(db, since)
    return CostReport(
        days=days,
        now=now,
        queue=queue_state(db, now),
        total=sum(daily, Usage("total")),
        by_day=daily,
        by_model=by_model(db, since),
        by_task=by_task(db, since),
        by_source=by_source(db, since),
        by_step=by_step(db, since),
        failed_runs=failed_runs(db, since),
    )
