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
from app.models import Claim, ImportBatch, LLMBatchItem, LLMCall, ResearchRun, Tenant
from app.pii.crypto import PiiCipher
from app.research.steps import DEFAULT_STEPS
from app.worker import drain
from tests.factories import ImageFetcher, seed_tenant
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
    with system_session() as db:  # a list, not a single lookup, with half-price mode on (D110)
        db.execute(update(ImportBatch).values(row_count=19))
        tenant = db.get(Tenant, seed.tenant_id)
        assert tenant is not None
        tenant.settings = {**(tenant.settings or {}), "batch_ai": True}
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
        drain(worker_id="w1", fetcher=ImageFetcher(), settings=settings, llm=router,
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
    # Images are asked live (D109): a queued request would keep the picture in the database.
    assert {i.task for i in items} == {"extract", "verify"}
    assert all(i.status == "succeeded" and i.charged and i.request is None for i in items)
    # Each charged once; what is new and attractive is asked live too, at the last entry (D125).
    assert sorted(c.task for c in calls) == ["extract", "highlights", "images", "verify"]
    assert run.cost_inr == sum((c.cost_inr for c in calls), Decimal(0))
    assert run.attempts <= 1  # waiting for answers used no attempts
    assert any(c.status == "verified" for c in claims)
    assert json.dumps([i.batch_id for i in items])  # every item went through a batch


class Recorder:
    """A Message Batches stand-in that records what is sent and never finishes."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def submit(self, requests: list[tuple[str, dict[str, Any]]]) -> str:
        self.sent += [cid for cid, _ in requests]
        return "msgbatch_rec"

    def ended(self, batch_id: str) -> bool:
        return False

    def results(self, batch_id: str) -> list[tuple[str, Completion | None, str | None]]:
        return []


def _run_with_items(seed: Any, cipher: PiiCipher, *estimates: str) -> tuple[uuid.UUID, uuid.UUID]:
    """A list run with batched requests waiting, each with its estimate; (batch id, run id)."""
    customer_id = _seed(seed, cipher, budget="10")
    with system_session() as db:
        batch_id = db.scalars(select(ImportBatch.id)).one()
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer_id, batch_id=batch_id)
        db.add(run)
        db.commit()
        run_id = run.id
    broker = DbBatchBroker()
    for i, estimate in enumerate(estimates):
        broker.enqueue(BatchKey(seed.tenant_id, run_id, customer_id), f"h{i}", task="extract",
                       model="claude-haiku-5-5", prompt_version="v", request={"n": i},
                       estimate_inr=Decimal(estimate))  # fmt: skip
    return batch_id, run_id


@pytest.mark.usefixtures("db_clean")
def test_queued_batch_requests_hold_the_budget_until_charged(cipher: PiiCipher) -> None:
    """Audit H4: a request waiting in a batch counts against the month and the list limit, so
    a long list cannot queue more than the budget; once charged, the real cost counts instead."""
    from app.research.budget import month_left, month_spent
    from app.research.queue import batch_spent

    seed = seed_tenant("LGD", "admin@lgd.test")
    batch_id, _ = _run_with_items(seed, cipher, "6.5", "2")
    with system_session() as db:
        tenant = db.get(Tenant, seed.tenant_id)
        batch = db.get(ImportBatch, batch_id)
        assert tenant is not None
        assert batch is not None
        assert month_spent(db, seed.tenant_id) == Decimal("8.5")
        assert month_left(db, tenant) == Decimal("1.5")  # a third request of 2 is now refused
        assert batch_spent(db, batch) == Decimal("8.5")
        first = db.scalars(select(LLMBatchItem).where(LLMBatchItem.request_hash == "h0")).one()
        first.status, first.charged = "succeeded", True  # read and charged by its run
        db.commit()
        assert month_spent(db, seed.tenant_id) == Decimal("2")  # its LLMCall counts instead


@pytest.mark.usefixtures("db_clean")
def test_a_cancelled_list_sends_nothing_and_a_paused_list_waits(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    batch_id, _ = _run_with_items(seed, cipher, "1", "1")
    service = Recorder()
    with system_session() as db:
        db.execute(update(ImportBatch).values(research_status="paused"))
        db.commit()
    assert poll_batches(service)["sent"] == 0  # paused: held, still new
    with system_session() as db:
        assert {i.status for i in db.scalars(select(LLMBatchItem))} == {"new"}
        db.execute(update(ImportBatch).where(ImportBatch.id == batch_id)
                   .values(research_status="cancelled"))  # fmt: skip
        db.commit()
    assert poll_batches(service)["sent"] == 0
    assert service.sent == []  # never billed for an answer nobody reads
    with system_session() as db:
        items = db.scalars(select(LLMBatchItem)).all()
    assert {(i.status, i.error) for i in items} == {("failed", "run cancelled")}


@pytest.mark.usefixtures("db_clean")
def test_an_answer_no_run_reads_is_charged_once(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    _, run_id = _run_with_items(seed, cipher, "3")
    with system_session() as db:
        item = db.scalars(select(LLMBatchItem)).one()
        item.status, item.request = "succeeded", None
        item.answer = {"text": "{}", "stop_reason": "end_turn", "input_tokens": 9000,
                       "output_tokens": 1000}  # fmt: skip
        db.execute(update(ResearchRun).values(status="cancelled"))
        db.commit()

    def price(model: str, completion: Completion) -> Decimal:
        return Decimal("1.2345")

    assert poll_batches(Recorder(), price)["settled"] == 1
    assert poll_batches(Recorder(), price)["settled"] == 0  # once
    with system_session() as db:
        calls = db.scalars(select(LLMCall)).all()
        run = db.get(ResearchRun, run_id)
        item = db.scalars(select(LLMBatchItem)).one()
    assert [(c.cost_inr, c.input_tokens, c.task) for c in calls] == [
        (Decimal("1.2345"), 9000, "extract")
    ]
    assert run is not None
    assert run.cost_inr == Decimal("1.2345")
    assert item.charged


class Failing(Recorder):
    def submit(self, requests: list[tuple[str, dict[str, Any]]]) -> str:
        raise RuntimeError("503 from the batch API")


@pytest.mark.usefixtures("db_clean")
def test_a_failed_send_puts_requests_back_to_wait(cipher: PiiCipher) -> None:
    """Audit M8: requests are marked before the network call; a send that fails returns them to
    waiting, so the next poll sends them once (never twice, never lost)."""
    seed = seed_tenant("LGD", "admin@lgd.test")
    _run_with_items(seed, cipher, "1", "1")
    assert poll_batches(Failing())["sent"] == 0
    with system_session() as db:
        assert {i.status for i in db.scalars(select(LLMBatchItem))} == {"new"}
    service = Recorder()
    assert poll_batches(service)["sent"] == 2
    assert len(service.sent) == 2


@pytest.mark.usefixtures("db_clean")
def test_a_lost_send_and_a_stuck_request_fail_over_to_the_live_model(cipher: PiiCipher) -> None:
    """Audit M8: a worker that died mid-send leaves requests marked as sending; and a request
    unanswered for over a day never will be. Both fail so their run answers live, instead of
    re-sending blind (paid twice) or looping forever."""
    import datetime as dt

    seed = seed_tenant("LGD", "admin@lgd.test")
    _, run_id = _run_with_items(seed, cipher, "1", "1")
    now = dt.datetime.now(dt.UTC)
    with system_session() as db:
        lost, stuck = db.scalars(select(LLMBatchItem).order_by(LLMBatchItem.request_hash)).all()
        lost.status, lost.sent_at = "submitting", now - dt.timedelta(hours=2)
        stuck.created_at = now - dt.timedelta(hours=27)
        db.execute(
            update(ResearchRun).values(status="queued", next_attempt_at=now + dt.timedelta(hours=1))
        )
        db.commit()
    service = Recorder()
    poll_batches(service)
    assert service.sent == []
    with system_session() as db:
        items = db.scalars(select(LLMBatchItem)).all()
        run = db.get(ResearchRun, run_id)
    assert {(i.status, i.error) for i in items} == {("failed", "stuck: answered live")}
    assert run is not None
    assert run.next_attempt_at is not None
    assert run.next_attempt_at <= dt.datetime.now(dt.UTC)  # woken to answer live


@pytest.mark.usefixtures("db_clean")
def test_a_batch_is_capped_by_size_not_only_by_count(
    cipher: PiiCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.llm.batch as batch_module

    seed = seed_tenant("LGD", "admin@lgd.test")
    _run_with_items(seed, cipher, "1", "1", "1")
    monkeypatch.setattr(batch_module, "MAX_BATCH_BYTES", 15)  # each request is about 8 bytes
    service = Recorder()
    assert poll_batches(service)["sent"] == 1
    assert poll_batches(service)["sent"] == 1  # the rest go in the next batch
