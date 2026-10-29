"""Message Batches (half price) for list runs: queue, wait, resume, charge once, fall back."""

import json
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update

from app.config import get_settings
from app.db.session import system_session
from app.llm.batch import DbBatchBroker, poll_batches
from app.llm.router import (
    AwaitingBatchError,
    BatchAnswer,
    BatchKey,
    Budget,
    CallLog,
    Completion,
    Router,
)
from app.models import Claim, ImportBatch, LLMBatchItem, LLMCall, ResearchRun
from app.pii.crypto import PiiCipher
from app.research.steps import DEFAULT_STEPS
from app.worker import drain
from tests.factories import seed_tenant
from tests.test_analyze_e2e import FakeModel, _seed  # pyright: ignore[reportPrivateUsage]
from tests.test_llm_router import Answer, ok

KEY = BatchKey(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())


class MemoryBroker:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.charged: set[uuid.UUID] = set()

    def lookup(self, key: BatchKey, request_hash: str) -> BatchAnswer | None:
        item = self.items.get(request_hash)
        if item is None:
            return None
        return BatchAnswer(item["id"], item["status"], item.get("completion"), item.get("error"))

    def enqueue(self, key: BatchKey, request_hash: str, **kw: Any) -> None:
        self.items[request_hash] = {"id": uuid.uuid4(), "status": "pending", **kw}

    def mark_charged(self, item_id: uuid.UUID) -> bool:
        if item_id in self.charged:
            return False
        self.charged.add(item_id)
        return True


class Named:
    def __init__(self, name: str, answers: list[Completion]) -> None:
        self.name, self.answers = name, answers

    def complete(self, **kw: Any) -> Completion:
        return self.answers.pop(0)


def _ask(router: Router, logs: list[CallLog]) -> Answer:
    return router.run("extract", system="s", content=[{"type": "text", "text": "docs"}],
                      output=Answer, prompt_version="v", budget=Budget(Decimal(15), None),
                      sink=logs.append, batch_key=KEY)  # fmt: skip


def test_queue_wait_answer_at_half_price_and_charge_once() -> None:
    broker = MemoryBroker()
    router = Router({"anthropic": Named("anthropic", [])}, get_settings(), batch=broker)
    logs: list[CallLog] = []

    with pytest.raises(AwaitingBatchError):
        _ask(router, logs)  # queued
    (item,) = broker.items.values()
    assert item["task"] == "extract"
    with pytest.raises(AwaitingBatchError):
        _ask(router, logs)  # still waiting: not queued twice
    assert len(broker.items) == 1

    answer = ok({"value": "x", "items": []}, (10_000, 2_000))
    item.update(status="succeeded", completion=answer)
    assert _ask(router, logs).value == "x"
    assert _ask(router, logs).value == "x"  # read again on a retried step
    assert len(logs) == 1  # charged once
    live = router.cost_inr("claude-haiku-5-5", answer)
    assert logs[0].cost_inr == (live / 2).quantize(Decimal("0.0001"))


def test_a_failed_batch_request_falls_back_to_the_next_model_live() -> None:
    broker = MemoryBroker()
    local = Named("ollama", [ok({"value": "local", "items": []})])
    settings = get_settings().model_copy(update={"llm_local_model": "ollama/qwen2.5:3b"})
    router = Router({"anthropic": Named("anthropic", []), "ollama": local}, settings,
                    batch=broker)  # fmt: skip
    logs: list[CallLog] = []
    with pytest.raises(AwaitingBatchError):
        router.run("pitch", system="s", content=[], output=Answer, prompt_version="v",
                   budget=Budget(Decimal(15), None), sink=logs.append, batch_key=KEY)  # fmt: skip
    (item,) = broker.items.values()
    item.update(status="failed", error="expired")
    budget = Budget(Decimal(15), None)
    result = router.run("pitch", system="s", content=[], output=Answer, prompt_version="v",
                        budget=budget, sink=logs.append, batch_key=KEY)  # fmt: skip
    assert result.value == "local"
    assert [c.provider for c in logs] == ["ollama"]


class FakeBatchService:
    """Stands in for the Message Batches API, answering with the scripted model."""

    def __init__(self, model: FakeModel) -> None:
        self.model = model
        self.batches: dict[str, list[tuple[str, dict[str, Any]]]] = {}

    def submit(self, requests: list[tuple[str, dict[str, Any]]]) -> str:
        batch_id = f"msgbatch_{len(self.batches)}"
        self.batches[batch_id] = requests
        return batch_id

    def ended(self, batch_id: str) -> bool:
        return True

    def results(self, batch_id: str) -> list[tuple[str, Completion | None, str | None]]:
        return [(cid, self.model.complete(**req), None) for cid, req in self.batches[batch_id]]


@pytest.mark.usefixtures("db_clean")
def test_a_list_run_goes_through_batches_and_finishes(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    _seed(seed, cipher)
    with system_session() as db:  # a list, not a single lookup
        db.execute(update(ImportBatch).values(row_count=19))
        db.commit()
    model = FakeModel()
    model.name = "anthropic"
    settings = get_settings()
    router = Router({"anthropic": model}, settings, batch=DbBatchBroker())
    service = FakeBatchService(model)

    def drain_ready() -> None:
        with system_session() as db:  # the poller's wake-up, without waiting in the test
            db.execute(update(ResearchRun).where(ResearchRun.status == "queued")
                       .values(next_attempt_at=ResearchRun.created_at))  # fmt: skip
            db.commit()
        drain(worker_id="w1", fetcher=None, settings=settings, llm=router,  # pyright: ignore[reportArgumentType]
              steps=[s for s in DEFAULT_STEPS if s[0] != "report"])  # fmt: skip

    rounds = 0
    drain_ready()
    while rounds < 6:
        with system_session() as db:
            run = db.scalars(select(ResearchRun)).one()
            if run.status != "queued":
                break
        poll_batches(service)
        drain_ready()
        rounds += 1

    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        items = db.scalars(select(LLMBatchItem)).all()
        calls = db.scalars(select(LLMCall)).all()
        claims = db.scalars(select(Claim).where(Claim.run_id == run.id)).all()
    assert run.status == "done"
    assert {i.task for i in items} == {"extract", "verify", "images"}
    assert all(i.status == "succeeded" and i.charged and i.request is None for i in items)
    assert sorted(c.task for c in calls) == ["extract", "images", "verify"]  # each charged once
    assert run.cost_inr == sum((c.cost_inr for c in calls), Decimal(0))
    assert run.attempts <= 1  # waiting for answers used no attempts
    assert any(c.status == "verified" for c in claims)
    assert json.dumps([i.batch_id for i in items])  # every item went through a batch
