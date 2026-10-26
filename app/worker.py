"""Research worker: `uv run python -m app.worker`.

Runs `worker_concurrency` threads, each claiming one research run at a time from Postgres.
Stop with Ctrl+C or SIGTERM; in-flight steps finish, and unfinished runs are reclaimed after
their lease expires.
"""

import logging
import os
import signal
import socket
import threading
import time
from collections.abc import Sequence
from types import FrameType

from app.admin.retention import run_retention
from app.config import Settings, get_settings
from app.crawl.fetcher import Fetcher, PageFetcher
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.router import Router
from app.research.pipeline import Step
from app.research.queue import claim_next, process_run
from app.research.steps import DEFAULT_STEPS
from app.sources.base import Adapter
from app.sources.chain import build_chains

log = logging.getLogger("app.worker")
IDLE_SLEEP_SECONDS = 2.0
RETENTION_INTERVAL_SECONDS = 24 * 3600


def make_fetcher(settings: Settings) -> Fetcher:
    return Fetcher(
        user_agent=settings.crawler_user_agent,
        max_bytes=settings.crawler_max_bytes,
        timeout=settings.crawler_timeout_seconds,
        max_redirects=settings.crawler_max_redirects,
        host_interval=settings.crawler_domain_interval_seconds,
    )


def make_router(settings: Settings) -> Router | None:
    if settings.anthropic_api_key is None:
        return None
    provider = AnthropicProvider(settings.anthropic_api_key.get_secret_value())
    return Router(provider, settings)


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
    next_retention = 0.0
    while not stop.is_set():
        if time.monotonic() >= next_retention:  # daily retention job (FR-24)
            try:
                log.info("retention: %s", run_retention())
            except Exception:
                log.exception("retention job failed")
            next_retention = time.monotonic() + RETENTION_INTERVAL_SECONDS
        stop.wait(1.0)
    for thread in threads:
        thread.join(timeout=settings.crawler_timeout_seconds + 5)
    fetcher.close()
    log.info("worker stopped")


if __name__ == "__main__":
    main()
