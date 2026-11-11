import datetime as dt
import uuid
from collections import Counter
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.crawl.fetcher import FetchResult
from app.db.session import system_session, tenant_session
from app.llm.router import CallLog
from app.models import Customer, ImportBatch, ResearchRun, RunStep
from app.research.analyze import ledger_sink
from app.research.pipeline import Step, StepContext, StepResult
from app.research.queue import (
    BatchControlError,
    claim_next,
    process_run,
    regenerate_report,
    requeue_after_review,
    set_research_status,
    start_research,
)
from app.worker import drain
from tests.factories import Seed, seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")


class NoFetch:
    def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> FetchResult:
        raise AssertionError("steps in these tests must not fetch")


def make_batch(seed: Seed, n: int, *, extra_status: str | None = None) -> uuid.UUID:
    with system_session() as db:
        batch = ImportBatch(
            tenant_id=seed.tenant_id,
            uploaded_by=seed.admin_id,
            file_name="f.csv",
            row_count=n,
            status="imported",
        )
        db.add(batch)
        db.flush()
        for i in range(n):
            db.add(
                Customer(
                    tenant_id=seed.tenant_id,
                    batch_id=batch.id,
                    source_row=i + 2,
                    kind="company",
                    company_name=f"Co {i}",
                    quality_score=80,
                    status="ready",
                )
            )
        if extra_status:
            db.add(
                Customer(
                    tenant_id=seed.tenant_id,
                    batch_id=batch.id,
                    source_row=99,
                    kind="company",
                    company_name="Other",
                    quality_score=10,
                    status=extra_status,
                )
            )
        db.commit()
        return batch.id


def start_batch(seed: Seed, batch_id: uuid.UUID, cap: Decimal | None = None) -> int:
    with tenant_session(seed.tenant_id) as db:
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        queued = start_research(db, batch=batch, budget_cap_inr=cap, user_id=seed.admin_id, ip=None)
        db.commit()
        return queued


def _control(seed: Seed, batch_id: uuid.UUID, action: str) -> None:
    with tenant_session(seed.tenant_id) as db:
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        set_research_status(db, batch=batch, action=action, user_id=seed.admin_id, ip=None)
        db.commit()


def _statuses(batch_id: uuid.UUID) -> Counter[str]:
    with system_session() as db:
        return Counter(
            db.scalars(select(ResearchRun.status).where(ResearchRun.batch_id == batch_id)).all()
        )


def _batch_status(batch_id: uuid.UUID) -> tuple[str, str | None]:
    with system_session() as db:
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        return batch.research_status, batch.research_note


def counting_steps(counter: Counter[str], cost: Decimal = Decimal(0)) -> list[Step]:
    def make(name: str) -> Step:
        def step(ctx: StepContext) -> StepResult:
            counter[name] += 1
            return StepResult(cost_inr=cost)

        return (name, step)

    return [make("one"), make("two")]


def drain_steps(steps: list[Step]) -> int:
    return drain(worker_id="w1", fetcher=NoFetch(), settings=get_settings(), steps=steps)


def test_start_queues_only_ready_customers_and_runs_to_done() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 3, extra_status="needs_fix")
    counter: Counter[str] = Counter()

    assert start_batch(seed, batch_id) == 3
    assert drain_steps(counting_steps(counter)) == 3

    assert _statuses(batch_id) == Counter({"done": 3})
    assert counter == Counter({"one": 3, "two": 3})
    assert _batch_status(batch_id) == ("done", None)


def test_start_twice_is_rejected_while_running() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)

    with pytest.raises(BatchControlError, match="already running"):
        start_batch(seed, batch_id)


def test_concurrent_claims_never_share_a_run() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 3)
    start_batch(seed, batch_id)
    settings = get_settings()

    claimed = [claim_next(f"w{i}", settings) for i in range(4)]

    assert len({c for c in claimed if c}) == 3
    assert claimed[3] is None


def test_crashed_run_resumes_after_last_completed_step() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    settings = get_settings()
    counter: Counter[str] = Counter()

    run_id = claim_next("dead-worker", settings)
    assert run_id is not None
    with system_session() as db:  # worker finished step "one", then died holding the lease
        run = db.get(ResearchRun, run_id)
        assert run is not None
        run.step = "one"
        run.lease_until = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
        db.commit()

    assert drain_steps(counting_steps(counter)) == 1

    assert counter == Counter({"two": 1})  # step one was not repeated
    assert _statuses(batch_id) == Counter({"done": 1})


def test_failing_step_retries_with_backoff_then_fails() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    settings = get_settings()

    def boom(ctx: StepContext) -> StepResult:
        raise RuntimeError("provider exploded with secret detail")

    for attempt in range(1, settings.run_max_attempts + 1):
        run_id = claim_next("w1", settings)
        assert run_id is not None, f"attempt {attempt} not claimable"
        process_run(
            run_id, worker_id="w1", fetcher=NoFetch(), settings=settings, steps=[("x", boom)]
        )
        with system_session() as db:
            run = db.get(ResearchRun, run_id)
            assert run is not None
            if attempt < settings.run_max_attempts:
                assert run.status == "queued"
                assert run.next_attempt_at > dt.datetime.now(dt.UTC)
                run.next_attempt_at = dt.datetime.now(dt.UTC)  # skip the wait
                db.commit()

    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        assert run.status == "failed"
        assert run.error is not None
        assert "secret detail" not in run.error  # only the exception type is stored
    assert _batch_status(batch_id)[0] == "done"


def test_pause_stops_between_steps_and_resume_finishes() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 2)
    start_batch(seed, batch_id)
    counter: Counter[str] = Counter()

    def pausing_one(ctx: StepContext) -> StepResult:
        counter["one"] += 1
        ctx.db.commit()
        if counter["paused"]:
            return StepResult()
        counter["paused"] += 1  # a lead presses Pause once, while the first step runs
        with tenant_session(seed.tenant_id) as other:
            batch = other.get(ImportBatch, batch_id)
            assert batch is not None
            if batch.research_status == "running":
                set_research_status(
                    other, batch=batch, action="pause", user_id=seed.admin_id, ip=None
                )
                other.commit()
        return StepResult()

    steps: list[Step] = [("one", pausing_one), counting_steps(counter)[1]]
    drain_steps(steps)

    assert _batch_status(batch_id)[0] == "paused"
    assert _statuses(batch_id) == Counter({"queued": 2})
    assert counter["two"] == 0

    _control(seed, batch_id, "resume")
    drain_steps(steps)
    assert _statuses(batch_id) == Counter({"done": 2})
    assert counter["two"] == 2


def test_cancel_cancels_queued_runs() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 3)
    start_batch(seed, batch_id)

    _control(seed, batch_id, "cancel")

    assert _statuses(batch_id) == Counter({"cancelled": 3})
    assert claim_next("w1", get_settings()) is None


def test_budget_cap_pauses_batch_and_blocks_resume() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 5)
    start_batch(seed, batch_id, cap=Decimal("10"))
    counter: Counter[str] = Counter()

    drain_steps(counting_steps(counter, cost=Decimal("3")))  # Rs 6 per customer

    status, note = _batch_status(batch_id)
    assert status == "paused"
    assert note == "Spending limit of ₹10 reached"
    # The cap is checked before every step; a step already started finishes, so spend may
    # exceed the cap by at most one step's cost: Rs 9 before customer 2's last step -> Rs 12.
    assert _statuses(batch_id) == Counter({"done": 2, "queued": 3})
    with system_session() as db:
        spent = sum(r.cost_inr for r in db.scalars(select(ResearchRun)))
    assert spent == Decimal(12)
    with pytest.raises(BatchControlError, match="spending limit is reached"):
        _control(seed, batch_id, "resume")
    # Raising the limit resumes in one step; it must clear what is already spent.
    with tenant_session(seed.tenant_id) as db:
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        with pytest.raises(BatchControlError, match=r"above the ₹12.00 already spent"):
            set_research_status(db, batch=batch, action="resume", user_id=seed.admin_id,
                                ip=None, new_cap=Decimal("11"))  # fmt: skip
        set_research_status(db, batch=batch, action="resume", user_id=seed.admin_id,
                            ip=None, new_cap=Decimal("40"))  # fmt: skip
        db.commit()
    assert _batch_status(batch_id) == ("running", None)
    drain_steps(counting_steps(counter, cost=Decimal("3")))
    assert _statuses(batch_id) == Counter({"done": 5})


def test_suppressed_customer_is_cancelled() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    with system_session() as db:
        customer = db.scalars(select(Customer)).one()
        customer.suppressed = True
        db.commit()

    drain_steps(counting_steps(Counter()))

    assert _statuses(batch_id) == Counter({"cancelled": 1})


def test_review_stop_then_requeue_continues_after_step() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    counter: Counter[str] = Counter()

    def needs_review(ctx: StepContext) -> StepResult:
        counter["website"] += 1
        return StepResult(stop_with="review", gaps=["Website needs a human look"])

    steps: list[Step] = [("website", needs_review), counting_steps(counter)[1]]
    drain_steps(steps)
    assert _statuses(batch_id) == Counter({"review": 1})
    assert _batch_status(batch_id)[0] == "done"

    with tenant_session(seed.tenant_id) as db:
        customer = db.scalars(select(Customer)).one()
        requeue_after_review(db, customer=customer)
        db.commit()
    drain_steps(steps)

    assert counter == Counter({"website": 1, "two": 1})
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        assert run.status == "partial"  # the gap is still on record
        assert run.gaps["items"] == ["Website needs a human look"]


def test_workers_never_touch_paused_batches() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    _control(seed, batch_id, "pause")

    assert claim_next("w1", get_settings()) is None


def test_a_failed_steps_spend_counts_toward_the_run() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    settings = get_settings()

    def pays_then_fails(ctx: StepContext) -> StepResult:
        ledger_sink(ctx)(
            CallLog(task="extract", provider="fake", model="m", prompt_version="v",
                    input_tokens=10, output_tokens=5, cache_read_tokens=0,
                    cache_write_tokens=0, cost_inr=Decimal("2.5"), latency_ms=1,
                    status="ok")
        )  # fmt: skip
        raise RuntimeError("model answer could not be stored")

    run_id = claim_next("w1", settings)
    assert run_id is not None
    process_run(run_id, worker_id="w1", fetcher=NoFetch(), settings=settings,
                steps=[("analyze", pays_then_fails)])  # fmt: skip

    with system_session() as db:
        run = db.get(ResearchRun, run_id)
        assert run is not None
        assert run.status == "queued"  # retried later
        assert run.cost_inr == Decimal("2.5")  # the paid call is not lost with the rollback
        failed = db.scalars(select(RunStep).where(RunStep.run_id == run_id)).one()
        assert (failed.outcome, failed.cost_inr) == ("failed", Decimal("2.5"))


def test_a_person_rerunning_starts_a_new_cap_pass() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    counter: Counter[str] = Counter()
    drain_steps(counting_steps(counter, cost=Decimal("12")))
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        assert (run.cost_inr, run.pass_cost_inr) == (Decimal("24"), Decimal("24"))

    with tenant_session(seed.tenant_id) as db:
        customer = db.scalars(select(Customer)).one()
        assert regenerate_report(db, customer=customer, user_id=seed.admin_id, ip=None)
        db.commit()
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        # The whole run's spend stays on record; the cap counts from here.
        assert (run.cost_inr, run.pass_cost_inr) == (Decimal("24"), Decimal(0))


def test_a_long_step_keeps_its_lease_so_no_one_else_claims_the_run() -> None:
    import threading
    import time

    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    settings = get_settings().model_copy(update={"run_lease_seconds": 3})
    stolen: list[uuid.UUID | None] = []

    def slow(ctx: StepContext) -> StepResult:
        time.sleep(5)  # longer than the lease
        return StepResult()

    def thief() -> None:
        time.sleep(4)  # after the original lease would have run out
        stolen.append(claim_next("w2", settings))

    run_id = claim_next("w1", settings)
    assert run_id is not None
    other = threading.Thread(target=thief)
    other.start()
    process_run(run_id, worker_id="w1", fetcher=NoFetch(), settings=settings,
                steps=[("slow", slow)])  # fmt: skip
    other.join()
    assert stolen == [None]
    assert _statuses(batch_id) == Counter({"done": 1})


def test_rerun_never_revives_an_older_run_beside_a_busy_one() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    drain_steps(counting_steps(Counter()))  # the first run finishes
    with system_session() as db:
        first = db.scalars(select(ResearchRun)).one()
        db.add(ResearchRun(tenant_id=first.tenant_id, customer_id=first.customer_id,
                           batch_id=first.batch_id))  # a newer run, still queued  # fmt: skip
        db.commit()

    with tenant_session(seed.tenant_id) as db:
        customer = db.scalars(select(Customer)).one()
        assert not regenerate_report(db, customer=customer, user_id=seed.admin_id, ip=None)
        requeue_after_review(db, customer=customer)
        db.commit()
    with system_session() as db:
        statuses = sorted(r.status for r in db.scalars(select(ResearchRun)))
    assert statuses == ["done", "queued"]  # the old run stayed finished


def test_starting_a_list_twice_at_once_queues_each_customer_once() -> None:
    """Audit M3: a double click or a second tab. The list is locked before it is checked, so
    one request queues the customers and the other is told research is already running."""
    import threading
    import time

    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 3)
    results: list[object] = []

    def start() -> None:
        with system_session() as db:
            batch = db.get(ImportBatch, batch_id)
            assert batch is not None
            try:
                queued = start_research(db, batch=batch, budget_cap_inr=None,
                                        user_id=seed.admin_id, ip=None)  # fmt: skip
                time.sleep(0.3)  # hold the lock while the other request arrives
                db.commit()
                results.append(queued)
            except BatchControlError as exc:
                results.append(str(exc))

    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(results, key=str) == [3, "Research is already running"]
    with system_session() as db:
        assert len(db.scalars(select(ResearchRun)).all()) == 3


def test_a_reuploaded_list_does_not_pay_for_briefed_customers_again() -> None:
    """Audit M10: after a re-upload the customers sit in the new list but their runs and
    briefings came from the old one. Start research skips the briefed ones, unless the new
    file changed their website (unresolved again)."""
    from app.models import Report

    seed = seed_tenant("A", "a@a.test")
    old = make_batch(seed, 3)
    new = make_batch(seed, 0)
    with system_session() as db:
        customers = db.scalars(select(Customer).where(Customer.batch_id == old)).all()
        for i, customer in enumerate(customers):
            run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=old,
                              status="done")  # fmt: skip
            db.add(run)
            db.flush()
            db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer.id,
                          version=1, summary_claims=[], pitch={}, dropped={}))  # fmt: skip
            customer.batch_id = new  # the re-upload
            customer.website_status = "unresolved" if i == 0 else "confirmed"  # 0's site changed
        db.commit()
        batch = db.get(ImportBatch, new)
        assert batch is not None
        queued = start_research(
            db, batch=batch, budget_cap_inr=None, user_id=seed.admin_id, ip=None
        )
        db.commit()
    assert queued == 1  # only the customer whose website the new file changed
