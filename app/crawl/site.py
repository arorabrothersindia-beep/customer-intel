"""Crawl a customer's own website: same site only, up to 30 pages, the useful pages first.

Pages about the company, its products, services, catalogue and contact details are fetched
before anything else; logins, carts, legal pages and files are skipped. Every fetch goes through
a `PageFetcher`, so robots.txt, timeouts, size limits and per-domain pacing apply as for any
other fetch, and the backend (the app's own fetcher or crawl4ai) is swappable.
"""

import hashlib
import heapq
import ipaddress
import re
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.crawl.extract import PageFacts, extract
from app.crawl.fetcher import TEXT_TYPES, FetchError, FetchResult, PageFetcher, validate_url
from app.crawl.netguard import Resolver, is_public_address, system_resolver

MAX_PAGES = 30
MAX_DEPTH = 3
# Links that fail (a PDF behind an ordinary link, a dead page) are skipped; after this many the
# crawl keeps what it has, rather than spend seconds on each of a long list of files (D144).
MAX_FAILURES = 6

# (pattern in the path or link text, priority): higher is fetched sooner.
_PRIORITY: tuple[tuple[str, int], ...] = (
    ("about", 9), ("who-we-are", 9), ("our-story", 8), ("company", 7),
    ("product", 9), ("service", 9), ("catalog", 8), ("catalogue", 8), ("collection", 7),
    ("wholesale", 7), ("shop", 5), ("brand", 5), ("solution", 6), ("what-we-do", 8),
    ("contact", 8), ("location", 6), ("store", 5), ("showroom", 6),
)  # fmt: skip
_SKIP = re.compile(
    r"(login|log-in|signin|sign-in|register|account|cart|basket|checkout|wishlist|privacy|terms|"
    r"cookie|policy|wp-admin|wp-json|/feed|/tag/|/author/|\?add-to-cart|"
    r"\.(pdf|jpe?g|png|gif|webp|svg|ico|zip|mp4|mp3|mov|css|js|xml|json|txt)$)",
    re.I,
)


@dataclass
class CrawledPage:
    url: str
    page: FetchResult
    facts: PageFacts
    priority: int

    @property
    def markdown(self) -> str:
        return self.facts.markdown


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def normalize(url: str) -> str:
    """One spelling per page: no fragment or query, lower-case host, no trailing slash."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), (parts.hostname or "").lower(), path, "", ""))


def priority(url: str, text: str = "") -> int:
    """How useful a page is likely to be for a sales briefing (0 = ordinary page)."""
    haystack = f"{urlsplit(url).path} {text}".lower()
    return max((score for word, score in _PRIORITY if word in haystack), default=0)


def crawl_site(
    fetcher: PageFetcher,
    start_url: str,
    *,
    max_pages: int = MAX_PAGES,
    first: FetchResult | None = None,
    parallel: int = 1,
) -> list[CrawledPage]:
    """Fetch up to `max_pages` pages of the site at `start_url`, best pages first.

    `first` is the already-fetched homepage, so it isn't fetched twice. Failures are skipped:
    a page that won't load is a smaller report, never an error. `parallel` pages are fetched
    at once, the next best starting as the oldest is read; the fetcher keeps each site's pace
    (D144). Pages are read in the order they were picked, so the result does not depend on
    which loads first.
    """
    max_pages = max(1, min(max_pages, MAX_PAGES))
    site = _host(start_url)
    seen: set[str] = {normalize(start_url)}
    bodies: set[str] = set()
    pages: list[CrawledPage] = []
    # Frontier ordered by (-priority, depth, discovery order).
    frontier: list[tuple[int, int, int, str]] = []
    order = 0

    def visit(url: str, page: FetchResult, depth: int) -> None:
        nonlocal order
        digest = hashlib.sha256(page.body).hexdigest()
        if digest in bodies or page.status >= 400 or _host(page.final_url) != site:
            return  # duplicate content, an error page, or a redirect off the site
        bodies.add(digest)
        facts = extract(page.text(), page.final_url)
        pages.append(CrawledPage(url, page, facts, priority(url)))
        if depth >= MAX_DEPTH:
            return
        for link in facts.links:
            if link.embed or _host(link.url) != site or _SKIP.search(link.url):
                continue
            key = normalize(link.url)
            if key in seen or urlsplit(key).scheme not in ("http", "https"):
                continue
            seen.add(key)
            order += 1
            heapq.heappush(frontier, (-priority(link.url, link.text), depth + 1, order, key))

    if first is not None:
        visit(start_url, first, 0)
    else:
        try:
            visit(start_url, fetcher.fetch(start_url), 0)
        except FetchError:
            return []

    def get(url: str) -> FetchResult | None:
        try:
            return fetcher.fetch(url)
        except FetchError:
            return None

    # A rolling window (D144): up to `parallel` pages loading; the oldest is read first, and as
    # each is read the next best link starts, so one slow page does not hold the others back.
    width = max(1, parallel)
    failures = 0
    loading: deque[tuple[int, str, Future[FetchResult | None]]] = deque()
    with ThreadPoolExecutor(max_workers=width) as pool:
        while True:
            while (
                frontier
                and len(loading) < width
                and len(pages) + len(loading) < max_pages
                and failures < MAX_FAILURES
            ):
                _neg, depth, _order, url = heapq.heappop(frontier)
                loading.append((depth, url, pool.submit(get, url)))
            if not loading:
                break
            depth, url, job = loading.popleft()
            page = job.result()
            if page is None or page.status >= 400:
                failures += 1
            if page is not None and len(pages) < max_pages:
                visit(url, page, depth)
    return pages


class Crawl4AIFetcher:
    """A `PageFetcher` backed by a crawl4ai server (its Docker image, reached over HTTP), so
    pages built by JavaScript can be read. Nothing from crawl4ai is installed in the app."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 60.0,
        client: httpx.Client | None = None,
        host_interval: float = 1.0,
        resolver: Resolver = system_resolver,
    ) -> None:
        self._client = client or httpx.Client(base_url=base_url, timeout=timeout)
        self._host_interval = host_interval
        self._resolver = resolver
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _guard(self, url: str) -> None:
        """crawl4ai dials the site itself, so check the address here the way the app's own
        fetcher does: public hosts on standard ports only."""
        validate_url(url)
        parts = urlsplit(url)
        host = parts.hostname or ""
        try:
            addresses = self._resolver(host, parts.port or 443)
        except OSError as exc:
            raise FetchError("host not found", url) from exc
        if not addresses or not all(is_public_address(ipaddress.ip_address(a)) for a in addresses):
            raise FetchError("blocked address", url)

    def _pace(self, url: str) -> None:
        """One request per site per `host_interval`, as with the app's fetcher."""
        host = (urlsplit(url).hostname or "").lower()
        with self._lock:
            wait = self._last.get(host, 0.0) + self._host_interval - time.monotonic()
            self._last[host] = time.monotonic() + max(wait, 0.0)
        if wait > 0:
            time.sleep(wait)

    def fetch(self, url: str, *, accept: tuple[str, ...] = TEXT_TYPES) -> FetchResult:
        self._guard(url)
        self._pace(url)
        payload = {
            "urls": [url],
            "crawler_config": {
                "type": "CrawlerRunConfig",
                "params": {"cache_mode": "bypass", "check_robots_txt": True},
            },
        }
        try:
            response = self._client.post("/crawl", json=payload)
        except httpx.HTTPError as exc:
            raise FetchError("crawler unavailable", url) from exc
        if response.status_code >= 400:
            raise FetchError(f"crawler HTTP {response.status_code}", url)
        try:
            body: object = response.json()
        except ValueError as exc:
            raise FetchError("crawler sent an unreadable reply", url) from exc
        results: object = (
            cast(dict[str, Any], body).get("results") if isinstance(body, dict) else None
        )
        item: object = (
            cast(list[object], results)[0] if isinstance(results, list) and results else None
        )
        first: dict[str, Any] = cast(dict[str, Any], item) if isinstance(item, dict) else {}
        if not first.get("success"):
            raise FetchError(str(first.get("error_message") or "crawl failed")[:80], url)
        html = str(first.get("html") or "")
        return FetchResult(
            url=url,
            final_url=str(first.get("redirected_url") or first.get("url") or url),
            status=int(first.get("status_code") or 200),
            content_type="text/html; charset=utf-8",
            body=html.encode(),
            truncated=False,
        )
