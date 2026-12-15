"""Research worker: `uv run python -m app.worker`.

Runs `worker_concurrency` threads, each claiming one research run at a time from Postgres.
Stop with Ctrl+C or SIGTERM; in-flight steps finish, and unfinished runs are reclaimed after
their lease expires.
"""

import datetime as dt
import logging
import os
import signal
import socket
import threading
import time
from collections.abc import Callable, Sequence
from decimal import Decimal
from types import FrameType

from app.admin.retention import run_retention
from app.chat.answer import answer_one, claim_next_answer
from app.config import Settings, get_settings
from app.crawl.fetcher import Fetcher, PageFetcher
from app.db.session import system_session
from app.llm.batch import BatchClient, DbBatchBroker, poll_batches
from app.llm.ollama_provider import OllamaProvider
from app.llm.router import Completion, LLMProvider, Router
from app.ops import alerts, health
from app.research.pipeline import Step
from app.research.queue import claim_next, process_run
from app.research.refresh import refresh_due_profiles
from app.research.steps import DEFAULT_STEPS
from app.sources.base import Adapter
from app.sources.chain import build_chains
from app.sources.integrity import audit_second_source, spot_check_permalinks

log = logging.getLogger("app.worker")
IDLE_SLEEP_SECONDS = 2.0
RETENTION_INTERVAL_SECONDS = 24 * 3600
ALERT_INTERVAL_SECONDS = 60
INTEGRITY_INTERVAL_SECONDS = 3600
REFRESH_INTERVAL_SECONDS = 24 * 3600  # checks daily; each customer is refreshed monthly


def make_fetcher(settings: Settings) -> Fetcher:
    return Fetcher(
        user_agent=settings.crawler_user_agent,
        max_bytes=settings.crawler_max_bytes,
        timeout=settings.crawler_timeout_seconds,
        max_redirects=settings.crawler_max_redirects,
        host_interval=settings.crawler_domain_interval_seconds,
        host_concurrency=settings.crawler_host_concurrency,
    )


def make_router(settings: Settings) -> Router | None:
    """The local model (Ollama) when one is configured, plus Anthropic when a key is set.
    Each task runs on whichever of its models has a provider here."""
    providers: dict[str, LLMProvider] = {}
    if (
        settings.local_model
        or settings.llm_local_vision_model
        or (settings.llm_pitch_model.startswith("ollama/"))
    ):
        providers["ollama"] = OllamaProvider(
            settings.ollama_url,
            num_ctx=settings.ollama_num_ctx,
            keep_alive=settings.ollama_keep_alive,
            parallel=settings.ollama_parallel,
        )
    if settings.anthropic_api_key is not None:
        # Imported only when a key is set: the SDK ships a compiled helper (jiter) that
        # Windows Smart App Control may block, and the rest of the worker must still run.
        try:
            from app.llm.anthropic_provider import AnthropicProvider

            providers["anthropic"] = AnthropicProvider(
                settings.anthropic_api_key.get_secret_value()
            )
        except ImportError as exc:
            log.error(
                "Anthropic library could not load (%s); paid-model tasks are skipped. On "
                "Windows with Smart App Control, run the worker in Docker: "
                "docker compose up -d worker",
                exc,
            )
    if not providers:
        return None
    batches = settings.llm_batch_mode and "anthropic" in providers
    return Router(providers, settings, batch=DbBatchBroker() if batches else None)


def make_batch_client(settings: Settings) -> "BatchClient | None":
    if not settings.llm_batch_mode or settings.anthropic_api_key is None:
        return None
    try:
        from app.llm.anthropic_provider import AnthropicBatches
    except ImportError:
        return None
    return AnthropicBatches(settings.anthropic_api_key.get_secret_value())


def drain(
    *,
    worker_id: str,
    fetcher: PageFetcher,
    settings: Settings,
    steps: Sequence[Step] = DEFAULT_STEPS,
    sources: dict[str, list[Adapter]] | None = None,
    llm: Router | None = None,
) -> int:
    """Process runs until none are claimable. Returns the number processed (used in tests)."""
    processed = 0
    while (run_id := claim_next(worker_id, settings)) is not None:
        process_run(
            run_id,
            worker_id=worker_id,
            fetcher=fetcher,
            settings=settings,
            steps=steps,
            sources=sources,
            llm=llm,
        )
        processed += 1
    return processed


def _loop(
    stop: threading.Event,
    worker_id: str,
    fetcher: PageFetcher,
    settings: Settings,
    sources: dict[str, list[Adapter]],
    llm: Router | None,
) -> None:
    while not stop.is_set():
        try:
            # Ask Culet questions first (D91): someone is waiting on the page for each one.
            message_id = claim_next_answer()
            if message_id is not None:
                answer_one(message_id, llm, settings)
                continue
            run_id = claim_next(worker_id, settings)
            if run_id is None:
                stop.wait(IDLE_SLEEP_SECONDS)
                continue
            process_run(
                run_id,
                worker_id=worker_id,
                fetcher=fetcher,
                settings=settings,
                sources=sources,
                llm=llm,
            )
        except Exception:
            log.exception("worker loop error")  # database outage etc.; keep the thread alive
            stop.wait(IDLE_SLEEP_SECONDS * 5)


class _Every:
    """Run `job` at most once per `seconds`; failures are logged, never fatal."""

    def __init__(self, seconds: float, name: str) -> None:
        self.seconds, self.name, self.due = seconds, name, 0.0

    def __call__(self, job: Callable[[], object]) -> None:
        if time.monotonic() < self.due:
            return
        self.due = time.monotonic() + self.seconds
        try:
            job()
        except Exception:
            log.exception("%s failed", self.name)


def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()

    def _stop(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    fetcher = make_fetcher(settings)
    sources = build_chains(settings)
    log.info(
        "sources: %s",
        {platform: [a.name for a in chain] for platform, chain in sources.items()},
    )
    llm = make_router(settings)
    log.info("language model: %s", "configured" if llm else "not configured (analysis skipped)")
    base = f"{socket.gethostname()}:{os.getpid()}"
    threads = [
        threading.Thread(
            target=_loop,
            args=(stop, f"{base}:{i}", fetcher, settings, sources, llm),
            daemon=True,
        )
        for i in range(settings.worker_concurrency)
    ]
    for thread in threads:
        thread.start()
    log.info("worker started with %d threads", len(threads))
    started_at = dt.datetime.now(dt.UTC)

    def _beat() -> None:
        with system_session() as db:
            health.beat(db, worker_id=base, started_at=started_at, threads=len(threads))

    def _alerts() -> None:
        with system_session() as db:
            alerts.evaluate(db, settings)

    def _integrity() -> None:
        with system_session() as db:
            log.info("SI-4 second-source audit: %s", audit_second_source(db, settings, sources))
            log.info("SI-5 permalink spot-check: %s", spot_check_permalinks(db, settings, fetcher))

    batch_client = make_batch_client(settings)

    def _batch_price(model: str, completion: Completion) -> Decimal:
        if llm is None:  # only passed when there is a router
            raise RuntimeError("no model router to price batch answers")
        return llm.cost_inr(model, completion, batch=True)

    def _batches() -> None:
        if batch_client is not None:
            counts = poll_batches(batch_client, _batch_price if llm is not None else None)
            if any(counts.values()):
                log.info("message batches: %s", counts)

    def _refresh() -> None:
        with system_session() as db:
            refresh_due_profiles(db, settings, sources)
            db.commit()

    batching = _Every(settings.llm_batch_poll_seconds, "message batches")
    heartbeat = _Every(settings.worker_heartbeat_seconds, "heartbeat")

    def _beating() -> None:
        # Its own thread (robust-4): an integrity pass of many slow fetches on the main loop
        # stopped the heartbeat, and /healthz/worker reported no worker while research ran.
        while not stop.is_set():
            heartbeat(_beat)
            stop.wait(1.0)

    beater = threading.Thread(target=_beating, name="heartbeat", daemon=True)
    beater.start()
    integrity = _Every(INTEGRITY_INTERVAL_SECONDS, "integrity checks")
    alerting = _Every(ALERT_INTERVAL_SECONDS, "alert check")
    retention = _Every(RETENTION_INTERVAL_SECONDS, "retention job")  # FR-24
    refreshing = _Every(REFRESH_INTERVAL_SECONDS, "monthly profile refresh")
    while not stop.is_set():
        batching(_batches)
        alerting(_alerts)
        integrity(_integrity)
        retention(lambda: log.info("retention: %s", run_retention()))
        refreshing(_refresh)
        stop.wait(1.0)
    for thread in threads:
        thread.join(timeout=settings.crawler_timeout_seconds + 5)
    beater.join(timeout=5)
    fetcher.close()
    log.info("worker stopped")


if __name__ == "__main__":
    main()
