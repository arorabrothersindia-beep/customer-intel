"""Polite, SSRF-safe page fetcher for customer websites.

Rules: http/https on default ports only, no credentials in URLs, every redirect hop
re-validated, robots.txt obeyed, at most `host_concurrency` requests open to a host and a new
one started at most once per interval (or per the site's robots.txt Crawl-delay, if longer),
body and time capped.
"""

import re
import ssl
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpcore

from app.crawl.netguard import BlockedAddressError, GuardedBackend

TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")


class FetchError(Exception):
    """Fetch failed in a way that is a gap in the report, not a bug (blocked, timeout, ...)."""

    def __init__(self, reason: str, url: str, *, transient: bool = False) -> None:
        super().__init__(f"{reason}: {url}")
        self.reason = reason
        self.url = url
        self.transient = transient  # the connection dropped mid-way: worth one more try


def ascii_url(url: str) -> str:
    """Links on real sites carry accents and other non-ASCII text ("/bagues-fiançailles");
    the HTTP layer takes only ASCII. Encode the host as IDNA and percent-encode the rest,
    leaving existing %XX escapes alone."""
    if url.isascii():
        return url
    parts = urlsplit(url)
    host = (parts.hostname or "").encode("idna").decode("ascii")
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    safe = "/%:@!$&'()*+,;=-._~"
    path = quote(parts.path, safe=safe)
    query = quote(parts.query, safe=safe + "?")
    return urlunsplit((parts.scheme, netloc, path, query, quote(parts.fragment, safe=safe)))


@dataclass(frozen=True, slots=True)
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str | None
    body: bytes
    truncated: bool
    redirects: tuple[str, ...] = ()

    def text(self) -> str:
        return decode_body(self.body, self.content_type)


class PageFetcher(Protocol):
    def fetch(self, url: str, *, accept: tuple[str, ...] = TEXT_TYPES) -> FetchResult: ...


@dataclass
class _HostState:
    slots: threading.Semaphore  # requests open to the host at once
    pace: threading.Lock = field(default_factory=threading.Lock)  # guards next_start
    next_start: float = 0.0  # when the next request to the host may start
    robots_lock: threading.Lock = field(default_factory=threading.Lock)
    robots: RobotFileParser | None = None
    robots_fetched_at: float = 0.0


def validate_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchError("unsupported scheme", url)
    if parts.username or parts.password:
        raise FetchError("credentials in URL", url)
    if not parts.hostname:
        raise FetchError("no host", url)
    default_port = 443 if parts.scheme == "https" else 80
    if parts.port not in (None, default_port):
        raise FetchError("non-standard port", url)
    return url


class Fetcher:
    def __init__(
        self,
        *,
        user_agent: str,
        max_bytes: int,
        timeout: float,
        max_redirects: int,
        host_interval: float,
        backend: GuardedBackend | None = None,
        robots_ttl: float = 3600.0,
        host_concurrency: int = 1,
    ) -> None:
        self.user_agent = user_agent
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.max_redirects = max_redirects
        self.host_interval = host_interval
        self.robots_ttl = robots_ttl
        self.host_concurrency = max(1, host_concurrency)
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl.create_default_context(),
            network_backend=backend or GuardedBackend(),
            max_connections=20,
        )
        self._hosts: dict[str, _HostState] = {}
        self._hosts_lock = threading.Lock()

    def close(self) -> None:
        self._pool.close()

    def fetch(self, url: str, *, accept: tuple[str, ...] = TEXT_TYPES) -> FetchResult:
        """GET a page, following redirects. Raises FetchError for blocked or failed fetches."""
        deadline = time.monotonic() + self.timeout
        current = validate_url(url)
        redirects: list[str] = []
        for _ in range(self.max_redirects + 1):
            if not self.allowed_by_robots(current):
                raise FetchError("disallowed by robots.txt", current)
            # A redirect is followed at once, as a browser does: it is one page, not another
            # request to space out (D144).
            status, headers, body, truncated = self._get(current, deadline, paced=not redirects)
            location = headers.get("location")
            if status in (301, 302, 303, 307, 308) and location:
                redirects.append(current)
                current = validate_url(urljoin(current, location))
                continue
            content_type = headers.get("content-type")
            if status < 400 and not _accepts(content_type, accept):
                raise FetchError(f"unsupported content type {content_type}", current)
            return FetchResult(
                url=url,
                final_url=current,
                status=status,
                content_type=content_type,
                body=_decode_encoding(headers.get("content-encoding"), body, self.max_bytes),
                truncated=truncated,
                redirects=tuple(redirects),
            )
        raise FetchError("too many redirects", url)

    def allowed_by_robots(self, url: str) -> bool:
        parts = urlsplit(url)
        state = self._host(parts.scheme, parts.netloc)
        with state.robots_lock:  # pages fetched together read robots.txt once
            now = time.monotonic()
            if state.robots is None or now - state.robots_fetched_at > self.robots_ttl:
                state.robots = self._load_robots(f"{parts.scheme}://{parts.netloc}/robots.txt")
                state.robots_fetched_at = now
            return state.robots.can_fetch(self.user_agent, url)

    def _load_robots(self, robots_url: str) -> RobotFileParser:
        parser = RobotFileParser(robots_url)
        # Network failures (blocked, unreachable, timeout) propagate: the page fetch would
        # fail the same way, and the real reason is more useful than "disallowed".
        status, _, body, _ = self._get(robots_url, time.monotonic() + self.timeout)
        if status >= 500:
            parser.parse(["User-agent: *", "Disallow: /"])  # server trouble: do not crawl
        elif status >= 400:
            parser.parse([])  # no robots.txt: everything allowed
        else:
            parser.parse(body.decode("utf-8", "replace").splitlines())
        return parser

    def _host(self, scheme: str, netloc: str) -> _HostState:
        key = f"{scheme}://{netloc.lower()}"
        with self._hosts_lock:
            state = self._hosts.get(key)
            if state is None:
                state = self._hosts[key] = _HostState(threading.Semaphore(self.host_concurrency))
            return state

    def _interval(self, state: _HostState) -> float:
        """Seconds between request starts: ours, or the site's Crawl-delay if it asks for more."""
        delay = state.robots.crawl_delay(self.user_agent) if state.robots is not None else None
        try:
            return max(self.host_interval, float(delay or 0))
        except (TypeError, ValueError):
            return self.host_interval

    def _wait_turn(self, state: _HostState) -> None:
        """Take the host's next start time, then sleep until it (D144)."""
        with state.pace:
            now = time.monotonic()
            start = max(now, state.next_start)
            state.next_start = start + self._interval(state)
        if start > now:
            time.sleep(start - now)

    def _get(
        self, url: str, deadline: float, *, paced: bool = True
    ) -> tuple[int, dict[str, str], bytes, bool]:
        parts = urlsplit(url)
        state = self._host(parts.scheme, parts.netloc)
        with state.slots:  # at most host_concurrency requests open to the host
            if paced:
                self._wait_turn(state)
            try:
                return self._request(url, deadline)
            except FetchError as exc:
                # One more try when an open connection dropped (D73), if time is left; a refused
                # connection or an unknown domain would only fail again.
                if not exc.transient or deadline - time.monotonic() < 2 * self.host_interval:
                    raise
                self._wait_turn(state)
                return self._request(url, deadline)

    def _request(self, url: str, deadline: float) -> tuple[int, dict[str, str], bytes, bool]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchError("timed out", url)
        timeouts = {"connect": min(5.0, remaining), "read": remaining, "pool": remaining}
        headers = [
            (b"User-Agent", self.user_agent.encode()),
            (b"Accept", b"text/html,application/xhtml+xml;q=0.9,text/plain;q=0.8"),
            (b"Accept-Encoding", b"gzip, deflate"),
            (b"Accept-Language", b"en;q=0.9, *;q=0.5"),
        ]
        try:
            with self._pool.stream(
                "GET", ascii_url(url), headers=headers, extensions={"timeout": timeouts}
            ) as response:
                head = {
                    k.decode("latin-1").lower(): v.decode("latin-1") for k, v in response.headers
                }
                chunks: list[bytes] = []
                size = 0
                truncated = False
                for chunk in response.iter_stream():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= self.max_bytes:
                        truncated = True
                        break
                    if time.monotonic() > deadline:
                        raise FetchError("timed out", url)
                return response.status, head, b"".join(chunks)[: self.max_bytes], truncated
        except BlockedAddressError as exc:
            raise FetchError("blocked address", url) from exc
        except httpcore.TimeoutException as exc:
            raise FetchError("timed out", url) from exc
        except (httpcore.ReadError, httpcore.WriteError, httpcore.RemoteProtocolError) as exc:
            raise FetchError("connection failed", url, transient=True) from exc
        except (httpcore.NetworkError, httpcore.ProtocolError, httpcore.UnsupportedProtocol) as exc:
            raise FetchError("connection failed", url) from exc


def _accepts(content_type: str | None, accept: tuple[str, ...]) -> bool:
    if content_type is None:
        return False
    return content_type.split(";", 1)[0].strip().lower() in accept


def _decode_encoding(encoding: str | None, body: bytes, max_bytes: int) -> bytes:
    """Undo gzip/deflate with an output cap, so a compression bomb cannot exhaust memory."""
    encoding = (encoding or "").strip().lower()
    if encoding in ("", "identity"):
        return body
    if encoding not in ("gzip", "x-gzip", "deflate"):
        raise FetchError(f"unsupported content encoding {encoding}", "")
    wbits = 16 + zlib.MAX_WBITS if "gzip" in encoding else zlib.MAX_WBITS
    try:
        return zlib.decompressobj(wbits).decompress(body, max_bytes)
    except zlib.error:
        try:  # some servers send raw deflate under the gzip label
            return zlib.decompressobj(-zlib.MAX_WBITS).decompress(body, max_bytes)
        except zlib.error as exc:  # D73: a broken body is this page's failure, not the crawl's
            raise FetchError(f"broken {encoding} body", "") from exc


_META_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?([\w-]+)""", re.I)


def decode_body(body: bytes, content_type: str | None) -> str:
    charset = None
    if content_type and "charset=" in content_type.lower():
        charset = content_type.lower().split("charset=", 1)[1].split(";")[0].strip(" \"'")
    if charset is None and (match := _META_CHARSET.search(body[:4096])):
        charset = match.group(1).decode("ascii", "ignore")
    try:
        return body.decode(charset or "utf-8", "replace")
    except LookupError:
        return body.decode("utf-8", "replace")
