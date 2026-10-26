"""Load test: 300 customers through the full pipeline with the real worker loop.

Skipped by default. Run with:
    $env:LOAD_TEST = "1"; $env:REQUIRE_DB = "1"; uv run python -m pytest tests/test_load.py -s

External calls are simulated with realistic latencies scaled by LOAD_LATENCY_SCALE (default
0.01, so 300 customers take about a minute). Measured overhead (database, queue, parsing)
is added to the unscaled latencies to project a real night. Injected faults: 10% of primary
provider calls fail over to the fallback, 5% of profiles are private.
"""

import datetime as dt
import hashlib
import json
import os
import re
import statistics
import threading
import time
from decimal import Decimal
from typing import Any, Literal

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.crawl.fetcher import FetchResult
from app.db.session import system_session, tenant_session
from app.llm.router import Completion, Router
from app.models import (
    Customer,
    ImportBatch,
    LLMCall,
    ProviderCall,
    Report,
    ResearchRun,
    RunStep,
)
from app.reports.profile import save_profile
from app.research.queue import TERMINAL, start_research
from app.sources.base import Adapter, CallRecord, Post, ProfileMeta, ProfileTarget, SourceError
from app.worker import _loop  # pyright: ignore[reportPrivateUsage]
from tests.factories import seed_tenant

pytestmark = [
    pytest.mark.usefixtures("db_clean"),
    pytest.mark.skipif(os.environ.get("LOAD_TEST") != "1", reason="set LOAD_TEST=1"),
]

CUSTOMERS = int(os.environ.get("LOAD_CUSTOMERS", "300"))
SCALE = float(os.environ.get("LOAD_LATENCY_SCALE", "0.01"))
NIGHT_HOURS = 8
# Realistic seconds per external call (pessimistic for scraping actors).
REAL = {"page": 2.0, "profile": 8.0, "posts": 40.0, "extract": 20.0, "verify": 10.0,
        "images": 12.0, "pitch": 25.0}  # fmt: skip
NUMBER = re.compile(r"lumengems(\d+)")


def _sleep(kind: str) -> None:
    time.sleep(REAL[kind] * SCALE)


def _bucket(text: str) -> int:
    return int(hashlib.sha256(text.encode()).hexdigest()[:4], 16) % 100


class FakeWeb:
    def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> FetchResult:
        _sleep("page")
        match = NUMBER.search(url)
        if match is None or not url.rstrip("/").endswith(".test"):
            return FetchResult(url, url, 404, "text/html", b"", False)
        name = f"Lumen Gems {match.group(1)}"
        html = (
            f"<html><head><title>{name}</title></head><body><h1>{name}</h1>"
            f"<p>{name} designs lab-grown diamond rings in Austin, Texas.</p>"
            f'<footer><a href="https://www.instagram.com/lumengems{match.group(1)}/">IG</a>'
            "</footer></body></html>"
        )
        return FetchResult(url, url, 200, "text/html; charset=utf-8", html.encode(), False)


class FakeProvider:
    def __init__(self, name: str, *, flaky: bool, price: str) -> None:
        self.name, self.flaky, self.price = name, flaky, Decimal(price)
        self.lock = threading.Lock()
        self.calls = 0

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal:
        return self.price * results

    def _record(self, op: Literal["profile", "posts"], n: int, ok: bool = True) -> CallRecord:
        return CallRecord(self.name, op, n, n, self.price * n, 5, "ok" if ok else "error",
                          None if ok else "unavailable")  # fmt: skip

    def _maybe_fail(self, target: ProfileTarget, op: Literal["profile", "posts"]) -> None:
        with self.lock:
            self.calls += 1
        if self.flaky and _bucket(target.handle + op) < 10:
            raise SourceError("unavailable", "injected", self._record(op, 0, ok=False))

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        _sleep("profile")
        self._maybe_fail(target, "profile")
        private = _bucket(target.handle) >= 95
        now = dt.datetime.now(dt.UTC)
        meta = ProfileMeta(account_type="business", posts_count=80, is_private=private,
                           last_post_at=now - dt.timedelta(days=2), followers=4200)  # fmt: skip
        return meta, self._record("profile", 1)

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        _sleep("posts")
        self._maybe_fail(target, "posts")
        now = dt.datetime.now(dt.UTC)
        posts = [
            Post(f"{target.handle}-{i}", f"https://www.instagram.com/p/{target.handle}{i}/",
                 now - dt.timedelta(days=3 * i + 1),
                 caption=f"New bridal drop {i} with oval solitaires #bridal #lgd",
                 hashtags=["bridal", "lgd"], metrics={"likes": 50 + i, "comments": 3},
                 thumbnail_url=f"https://cdn.test/{target.handle}/{i}.jpg")
            for i in range(limit)
        ]  # fmt: skip
        return posts, self._record("posts", len(posts))


DOC = re.compile(r'<document id="(\w+)" type="\w+" source="[^"]*">\n(.*?)\n</document>', re.S)


class FakeModel:
    name = "fake"

    def complete(self, **kw: Any) -> Completion:
        system: str = kw["system"]
        text = " ".join(c.get("text", "") for c in kw["content"] if c["type"] == "text")
        if system.startswith("You extract facts"):
            _sleep("extract")
            docs = DOC.findall(text)[:6]
            data: dict[str, Any] = {"claims": [
                {"field": "product" if d.startswith("S") else "content_theme",
                 "text": f"{d}: {' '.join(body.split()[:6])}",
                 "evidence": [{"doc": d, "quote": " ".join(body.split()[:5])}]}
                for d, body in docs if body.strip()
            ]}  # fmt: skip
            return Completion(json.dumps(data), "end_turn", 9000, 900)
        if system.startswith("You check whether"):
            _sleep("verify")
            numbers = re.findall(r"^(\d+)\. Claim:", text, re.M)
            data = {"results": [{"claim": int(n), "verdict": "supported", "note": "ok"}
                                for n in numbers]}  # fmt: skip
            return Completion(json.dumps(data), "end_turn", 3000, 300)
        if system.startswith("You prepare a salesperson"):
            _sleep("pitch")
            ids = re.findall(r"^(C\d+) ", text, re.M)
            cid = ids[:1]
            data = {
                "summary": {"text": "Designs lab-grown rings.", "claims": cid, "factual": True},
                "opportunities": [{"product_ref": "LGD-SOL", "title": "Solitaires for bridal",
                                   "rationale": "Bridal drops feature solitaires.",
                                   "claims": cid}],
                "opener": {"text": "Saw your bridal drop.", "claims": cid, "factual": True},
                "talking_points": [{"text": f"Point {i} about your bridal line.",
                                    "claims": [c], "factual": True} for i, c in enumerate(ids[:6])],
                "objections": [{"objection": "Price", "response": "We match budgets.",
                                "claims": []}],
            }  # fmt: skip
            return Completion(json.dumps(data), "end_turn", 5000, 1500)
        _sleep("images")
        return Completion(json.dumps({"observations": []}), "end_turn", 6000, 200)


def _seed() -> tuple[Any, Any]:
    seed = seed_tenant("Load", "load@lgd.test")
    with system_session() as db:
        batch = ImportBatch(
            tenant_id=seed.tenant_id,
            uploaded_by=seed.admin_id,
            file_name="load.csv",
            row_count=CUSTOMERS,
            status="imported",
        )
        db.add(batch)
        db.flush()
        for i in range(CUSTOMERS):
            db.add(Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=i + 2,
                            kind="company", company_name=f"Lumen Gems {i}",
                            company_key=f"lumen gems {i}", city="Austin", country="US",
                            website_url=f"https://lumengems{i}.test/",
                            business_domain=f"lumengems{i}.test", quality_score=90,
                            status="ready"))  # fmt: skip
        db.commit()
    with tenant_session(seed.tenant_id) as db:
        save_profile(db, tenant_id=seed.tenant_id,
                     offering="Certified lab-grown diamonds for jewellers.",
                     segments="Independent US jewellers.", proof_points="IGI certificates.",
                     products_text="LGD-SOL | Lab-grown solitaires | IGI round and oval | mid",
                     user_id=seed.admin_id, ip=None)  # fmt: skip
        found = db.get(ImportBatch, batch.id)
        assert found is not None
        start_research(db, batch=found, budget_cap_inr=None, user_id=seed.admin_id, ip=None)
        db.commit()
    return seed, batch.id


def test_three_hundred_customers_fit_in_a_night() -> None:
    settings = get_settings().model_copy(update={"per_customer_cap_inr": Decimal(15)})
    _seed()
    primary = FakeProvider("provider_primary:1", flaky=True, price="0.004")
    fallback = FakeProvider("provider_fallback:1", flaky=False, price="0.02")
    sources: dict[str, list[Adapter]] = {"instagram": [primary, fallback]}
    router = Router(FakeModel(), settings)
    stop = threading.Event()
    threads = [
        threading.Thread(target=_loop, args=(stop, f"load:{i}", FakeWeb(), settings, sources,
                                             router), daemon=True)
        for i in range(settings.worker_concurrency)
    ]  # fmt: skip

    started = time.monotonic()
    for t in threads:
        t.start()
    while True:
        with system_session() as db:
            open_runs = db.scalar(
                select(func.count())
                .select_from(ResearchRun)
                .where(ResearchRun.status.not_in(TERMINAL))
            )
        if open_runs == 0:
            break
        assert time.monotonic() - started < 1800, "load test did not finish in 30 min"
        time.sleep(0.5)
    wall = time.monotonic() - started
    stop.set()
    for t in threads:
        t.join(timeout=10)

    with system_session() as db:
        runs = db.scalars(select(ResearchRun)).all()
        steps = db.scalars(select(RunStep)).all()
        reports = db.scalar(select(func.count()).select_from(Report)) or 0
        provider_cost = db.scalar(select(func.sum(ProviderCall.cost_inr))) or Decimal(0)
        llm_cost = db.scalar(select(func.sum(LLMCall.cost_inr))) or Decimal(0)
        llm_calls = dict(
            db.execute(select(LLMCall.task, func.count()).group_by(LLMCall.task)).all()
        )

    statuses: dict[str, int] = {}
    for run in runs:
        statuses[run.status] = statuses.get(run.status, 0) + 1
    per_step: dict[str, list[int]] = {}
    for s in steps:
        per_step.setdefault(s.step, []).append(s.duration_ms)
    ok_per_run = {(s.run_id, s.step) for s in steps if s.outcome in ("ok", "stopped")}
    costs = [run.cost_inr for run in runs]

    # Latency actually simulated per customer, from what was called.
    sim_real = (
        sum(len(v) for k, v in per_step.items() if k == "website") * REAL["page"]
        + (primary.calls + fallback.calls) / 2 * (REAL["profile"] + REAL["posts"])
        + sum(llm_calls.get(t, 0) * REAL[t] for t in ("extract", "verify", "images", "pitch"))
    )
    threads_n = settings.worker_concurrency
    overhead_per_run = max(wall * threads_n - sim_real * SCALE, 0) / CUSTOMERS
    projected_hours = (sim_real + overhead_per_run * CUSTOMERS) / threads_n / 3600

    print(f"\n--- load test: {CUSTOMERS} customers, {threads_n} worker threads, scale {SCALE}")
    print(f"wall {wall:.1f} s; statuses {statuses}; reports {reports}")
    for name, durations in per_step.items():
        print(f"  {name:8s} n={len(durations):4d} median {statistics.median(durations):6.0f} ms "
              f"p95 {sorted(durations)[int(len(durations) * 0.95) - 1]:6.0f} ms")  # fmt: skip
    print(f"overhead per customer {overhead_per_run * 1000:.0f} ms (db, queue, parsing)")
    print(f"projected real night: {projected_hours:.1f} h (limit {NIGHT_HOURS} h)")
    print(f"cost: avg Rs {statistics.mean(costs):.2f}, max Rs {max(costs):.2f}; "
          f"provider Rs {provider_cost:.2f}, model Rs {llm_cost:.2f}")  # fmt: skip
    print(f"provider calls: primary {primary.calls}, fallback {fallback.calls}")
    gap_counts: dict[str, int] = {}
    for run in runs:
        for gap in run.gaps.get("items", []):
            gap_counts[gap] = gap_counts.get(gap, 0) + 1
    print(f"gaps: {gap_counts}")

    assert set(statuses) <= {"done", "partial"}, statuses
    assert len(ok_per_run) == len({(s.run_id, s.step) for s in steps})  # no step ran twice OK
    assert not any(s.outcome == "failed" for s in steps)
    assert reports == CUSTOMERS
    assert fallback.calls > 0  # injected outages were absorbed by the fallback
    assert sum(costs) == provider_cost + llm_cost  # every rupee is in a ledger
    assert max(costs) <= Decimal(15)  # PRD hard stop per customer
    assert projected_hours <= NIGHT_HOURS
