"""Message Batches (half price) for list runs: storage for the router, and the poller.

The router calls `DbBatchBroker` from a research step: a new request is stored and the step
waits; the worker's poller (`poll_batches`) sends waiting requests in one batch, collects
answers when the batch ends, and wakes the runs that asked. Requests that fail, expire or are
canceled come back as failed, and the router moves on to the next model (live).
"""

import datetime as dt
import json
import logging
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from app.db.session import system_session
from app.llm.router import BatchAnswer, BatchKey, Completion
from app.models import ImportBatch, LLMBatchItem, LLMCall, ResearchRun

log = logging.getLogger(__name__)

MAX_PER_BATCH = 5_000  # well under the API's 100,000 requests / 256 MB
MAX_BATCH_BYTES = 200 * 1024 * 1024  # under the API's 256 MB per batch (audit M8)
# A request marked as being sent whose send never finished (the worker died mid-call) is
# not sent again blind; after this long it fails and the run answers live instead.
LOST_SUBMIT_AFTER = dt.timedelta(hours=1)
# Batch results expire after a day: anything still unanswered after this fails, so its run
# falls back to the live model instead of waiting forever (audit M8).
STUCK_AFTER = dt.timedelta(hours=26)
SETTLE_AFTER = dt.timedelta(hours=24)  # an answer no run has read by then is charged as is
Pricer = Callable[[str, Completion], Decimal]  # (model, completion) -> rupees, batch price


class BatchClient(Protocol):
    def submit(self, requests: list[tuple[str, dict[str, Any]]]) -> str: ...

    def ended(self, batch_id: str) -> bool: ...

    def results(self, batch_id: str) -> list[tuple[str, Completion | None, str | None]]: ...


class DbBatchBroker:
    def lookup(self, key: BatchKey, request_hash: str) -> BatchAnswer | None:
        with system_session() as db:
            item = db.scalar(
                select(LLMBatchItem).where(
                    LLMBatchItem.run_id == key.run_id, LLMBatchItem.request_hash == request_hash
                )
            )
            if item is None:
                return None
            if item.status in ("new", "submitting", "submitted"):
                return BatchAnswer(item.id, "pending")
            if item.status == "failed" or item.answer is None:
                return BatchAnswer(item.id, "failed", error=item.error)
            a = item.answer
            completion = Completion(
                text=str(a.get("text", "")), stop_reason=a.get("stop_reason"),
                input_tokens=int(a.get("input_tokens", 0)),
                output_tokens=int(a.get("output_tokens", 0)),
                cache_read_tokens=int(a.get("cache_read_tokens", 0)),
                cache_write_tokens=int(a.get("cache_write_tokens", 0)),
            )  # fmt: skip
            return BatchAnswer(item.id, "succeeded", completion=completion)

    def enqueue(
        self, key: BatchKey, request_hash: str, *, task: str, model: str,
        prompt_version: str, request: dict[str, Any], estimate_inr: Decimal,
    ) -> None:  # fmt: skip
        with system_session() as db:
            db.add(
                LLMBatchItem(
                    tenant_id=key.tenant_id, run_id=key.run_id, customer_id=key.customer_id,
                    task=task, model=model, prompt_version=prompt_version,
                    request_hash=request_hash, request=request, status="new",
                    estimate_inr=estimate_inr,
                )
            )  # fmt: skip
            try:
                db.commit()
            except IntegrityError:  # already waiting (a retried step asked again)
                db.rollback()

    def mark_charged(self, item_id: uuid.UUID) -> bool:
        with system_session() as db:
            done = db.execute(
                update(LLMBatchItem)
                .where(LLMBatchItem.id == item_id, LLMBatchItem.charged.is_(False))
                .values(charged=True)
            )
            db.commit()
            return bool(getattr(done, "rowcount", 0))


def poll_batches(client: BatchClient, price: Pricer | None = None) -> dict[str, int]:
    """Send waiting requests, collect ended batches, wake their runs, and charge answers no
    run will read (given `price`). Safe to call often."""
    _fail_stuck()
    sent = _submit_new(client)
    answered = _collect(client)
    settled = _settle(price) if price is not None else 0
    return {"sent": sent, "answered": answered, "settled": settled}


def _submit_new(client: BatchClient) -> int:
    with system_session() as db:
        # A request of a cancelled run or list is never sent: it would be billed for an answer
        # nobody reads (audit H4).
        stopped = (
            select(ResearchRun.id)
            .outerjoin(ImportBatch, ImportBatch.id == ResearchRun.batch_id)
            .where(
                or_(ResearchRun.status == "cancelled", ImportBatch.research_status == "cancelled")
            )
        )
        db.execute(
            update(LLMBatchItem)
            .where(LLMBatchItem.status == "new", LLMBatchItem.run_id.in_(stopped))
            .values(status="failed", error="run cancelled", request=None)
        )
        # A paused list's requests wait until it resumes.
        items = db.scalars(
            select(LLMBatchItem)
            .join(ResearchRun, ResearchRun.id == LLMBatchItem.run_id)
            .outerjoin(ImportBatch, ImportBatch.id == ResearchRun.batch_id)
            .where(
                LLMBatchItem.status == "new",
                or_(ImportBatch.id.is_(None), ImportBatch.research_status == "running"),
            )
            .order_by(LLMBatchItem.created_at)
            .limit(MAX_PER_BATCH)
            .with_for_update(of=LLMBatchItem, skip_locked=True)
        ).all()
        if not items:
            db.commit()
            return 0
        chosen: list[LLMBatchItem] = []
        size = 0
        for item in items:  # by size too, not only by count (audit M8)
            size += len(json.dumps(item.request or {}))
            if chosen and size > MAX_BATCH_BYTES:
                break
            chosen.append(item)
        # Marked before the network call and committed: if the worker dies mid-send, these are
        # not sent again (and paid twice) on the next poll (audit M8).
        for item in chosen:
            item.status, item.sent_at = "submitting", dt.datetime.now(dt.UTC)
        db.commit()
        requests = [(item.id.hex, item.request or {}) for item in chosen]
        ids = [item.id for item in chosen]
    try:
        batch_id = client.submit(requests)
    except Exception:
        log.exception("batch submit failed; %d requests go back to waiting", len(ids))
        with system_session() as db:
            db.execute(
                update(LLMBatchItem)
                .where(LLMBatchItem.id.in_(ids), LLMBatchItem.status == "submitting")
                .values(status="new")
            )
            db.commit()
        return 0
    with system_session() as db:
        db.execute(
            update(LLMBatchItem)
            .where(LLMBatchItem.id.in_(ids))
            .values(status="submitted", batch_id=batch_id)
        )
        db.commit()
    log.info("batch %s: sent %d requests", batch_id, len(ids))
    return len(ids)


def _fail_stuck() -> int:
    """Requests whose send was lost, or that have waited past the batch's life, fail: their runs
    wake and answer with the live model (audit M8)."""
    now = dt.datetime.now(dt.UTC)
    with system_session() as db:
        stuck = db.scalars(
            select(LLMBatchItem).where(
                or_(
                    (LLMBatchItem.status == "submitting")
                    & (LLMBatchItem.sent_at < now - LOST_SUBMIT_AFTER),
                    LLMBatchItem.status.in_(("new", "submitted"))
                    & (LLMBatchItem.created_at < now - STUCK_AFTER),
                )
            )
        ).all()
        for item in stuck:
            item.status, item.error, item.request = "failed", "stuck: answered live", None
            item.answered_at = now
        if stuck:
            db.execute(
                update(ResearchRun)
                .where(
                    ResearchRun.id.in_({i.run_id for i in stuck}), ResearchRun.status == "queued"
                )
                .values(next_attempt_at=now)
            )
            log.warning(
                "message batches: %d stuck requests failed over to the live model", len(stuck)
            )
        db.commit()
        return len(stuck)


def _collect(client: BatchClient) -> int:
    with system_session() as db:
        batch_ids = list(
            db.scalars(
                select(LLMBatchItem.batch_id)
                .where(LLMBatchItem.status == "submitted", LLMBatchItem.batch_id.is_not(None))
                .distinct()
            )
        )
    answered = 0
    for batch_id in batch_ids:
        if batch_id is None or not client.ended(batch_id):
            continue
        results = {custom_id: (c, e) for custom_id, c, e in client.results(batch_id)}
        now = dt.datetime.now(dt.UTC)
        with system_session() as db:
            items = db.scalars(
                select(LLMBatchItem).where(
                    LLMBatchItem.batch_id == batch_id, LLMBatchItem.status == "submitted"
                )
            ).all()
            for item in items:
                completion, error = results.get(item.id.hex, (None, "missing"))
                if completion is not None:
                    item.status = "succeeded"
                    item.answer = {
                        "text": completion.text, "stop_reason": completion.stop_reason,
                        "input_tokens": completion.input_tokens,
                        "output_tokens": completion.output_tokens,
                        "cache_read_tokens": completion.cache_read_tokens,
                        "cache_write_tokens": completion.cache_write_tokens,
                    }  # fmt: skip
                else:
                    item.status, item.error = "failed", (error or "failed")[:60]
                item.request = None  # the page text stays in sources, not here too
                item.answered_at = now
                answered += 1
            # Wake the runs that were waiting for these answers.
            db.execute(
                update(ResearchRun)
                .where(
                    ResearchRun.id.in_({item.run_id for item in items}),
                    ResearchRun.status == "queued",
                )
                .values(next_attempt_at=now)
            )
            db.commit()
        log.info("batch %s: %d answers stored", batch_id, len(items))
    return answered


def _settle(price: Pricer) -> int:
    """Charge answers no run will read: the run stopped (cancelled, failed, finished) or the
    answer has waited a day. Anthropic bills them, so the ledger must show them (audit H4). A
    run that reads one later is not charged again: `mark_charged` succeeds only once."""
    now = dt.datetime.now(dt.UTC)
    with system_session() as db:
        items = db.scalars(
            select(LLMBatchItem)
            .join(ResearchRun, ResearchRun.id == LLMBatchItem.run_id)
            .where(
                LLMBatchItem.status == "succeeded",
                LLMBatchItem.charged.is_(False),
                or_(
                    ResearchRun.status.not_in(("queued", "running")),
                    LLMBatchItem.answered_at < now - SETTLE_AFTER,
                ),
            )
            .with_for_update(of=LLMBatchItem, skip_locked=True)
        ).all()
        for item in items:
            a = item.answer or {}
            completion = Completion(
                text="", stop_reason=a.get("stop_reason"),
                input_tokens=int(a.get("input_tokens", 0)),
                output_tokens=int(a.get("output_tokens", 0)),
                cache_read_tokens=int(a.get("cache_read_tokens", 0)),
                cache_write_tokens=int(a.get("cache_write_tokens", 0)),
            )  # fmt: skip
            cost = price(item.model, completion)
            db.add(
                LLMCall(
                    tenant_id=item.tenant_id, run_id=item.run_id, customer_id=item.customer_id,
                    task=item.task, provider="anthropic", model=item.model,
                    prompt_version=item.prompt_version,
                    input_tokens=completion.input_tokens, output_tokens=completion.output_tokens,
                    cache_read_tokens=completion.cache_read_tokens,
                    cache_write_tokens=completion.cache_write_tokens,
                    cost_inr=cost, latency_ms=0, status="ok",
                    stop_reason=completion.stop_reason, error="batch answer not read by its run",
                )
            )  # fmt: skip
            run = db.get(ResearchRun, item.run_id)
            if run is not None:
                run.cost_inr = (run.cost_inr or Decimal(0)) + cost
            item.charged = True
        db.commit()
        if items:
            log.info("message batches: settled %d answers no run read", len(items))
        return len(items)
