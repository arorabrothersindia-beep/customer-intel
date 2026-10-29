"""Message Batches (half price) for list runs: storage for the router, and the poller.

The router calls `DbBatchBroker` from a research step: a new request is stored and the step
waits; the worker's poller (`poll_batches`) sends waiting requests in one batch, collects
answers when the batch ends, and wakes the runs that asked. Requests that fail, expire or are
canceled come back as failed, and the router moves on to the next model (live).
"""

import datetime as dt
import logging
import uuid
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.db.session import system_session
from app.llm.router import BatchAnswer, BatchKey, Completion
from app.models import LLMBatchItem, ResearchRun

log = logging.getLogger(__name__)

MAX_PER_BATCH = 5_000  # well under the API's 100,000 requests / 256 MB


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
            if item.status in ("new", "submitted"):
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
        prompt_version: str, request: dict[str, Any],
    ) -> None:  # fmt: skip
        with system_session() as db:
            db.add(
                LLMBatchItem(
                    tenant_id=key.tenant_id, run_id=key.run_id, customer_id=key.customer_id,
                    task=task, model=model, prompt_version=prompt_version,
                    request_hash=request_hash, request=request, status="new",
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


def poll_batches(client: BatchClient) -> dict[str, int]:
    """Send waiting requests, collect ended batches, wake their runs. Safe to call often."""
    sent = _submit_new(client)
    answered = _collect(client)
    return {"sent": sent, "answered": answered}


def _submit_new(client: BatchClient) -> int:
    with system_session() as db:
        items = db.scalars(
            select(LLMBatchItem)
            .where(LLMBatchItem.status == "new")
            .order_by(LLMBatchItem.created_at)
            .limit(MAX_PER_BATCH)
            .with_for_update(skip_locked=True)
        ).all()
        if not items:
            return 0
        batch_id = client.submit([(item.id.hex, item.request or {}) for item in items])
        for item in items:
            item.status, item.batch_id = "submitted", batch_id
        db.commit()
        log.info("batch %s: sent %d requests", batch_id, len(items))
        return len(items)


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
