"""Local fake websites for crawler tests.

A ThreadingHTTPServer answers by (Host header, path). A fake resolver maps test hostnames to
127.0.0.1, and PortMapBackend sends connections for ports 80/443 to the server's real port,
so the production GuardedBackend and Fetcher run unmodified.
"""

import contextlib
import threading
import time
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpcore

from app.crawl.fetcher import Fetcher
from app.crawl.netguard import GuardedBackend, IPAddress, is_public_address


@dataclass
class Page:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=lambda: {"Content-Type": "text/html"})
    delay: float = 0.0


Route = Page | Callable[[], Page]


@dataclass
class Site:
    routes: dict[tuple[str, str], Route] = field(default_factory=dict[tuple[str, str], Route])
    hits: list[tuple[str, str, float]] = field(default_factory=list[tuple[str, str, float]])

    def add(self, host: str, path: str, page: Route) -> None:
        self.routes[(host, path)] = page

    def html(self, host: str, path: str, html: str, **kwargs: Any) -> None:
        self.add(host, path, Page(body=html.encode(), **kwargs))


def _handler(site: Site) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            host = (self.headers.get("Host") or "").split(":")[0]
            site.hits.append((host, self.path, time.monotonic()))
            route = site.routes.get((host, self.path))
            page = route() if callable(route) else route
            if page is None:
                page = Page(status=404, body=b"not found", headers={"Content-Type": "text/plain"})
            if page.delay:
                time.sleep(page.delay)
            self.send_response(page.status)
            for key, value in page.headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(page.body)))
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(page.body)  # the client may have hung up (timeouts, caps)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    return Handler


class PortMapBackend(httpcore.NetworkBackend):
    def __init__(self, port: int) -> None:
        self._port = port
        self._inner = httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        return self._inner.connect_tcp(host, self._port, timeout, local_address, socket_options)

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None
    ) -> httpcore.NetworkStream:
        raise NotImplementedError

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def loopback_or_public(address: IPAddress) -> bool:
    return str(address) == "127.0.0.1" or is_public_address(address)


@contextmanager
def serve(
    dns: dict[str, list[str]] | None = None,
    *,
    host_interval: float = 0.0,
    max_bytes: int = 200_000,
    timeout: float = 5.0,
    host_concurrency: int = 1,
) -> Generator[tuple[Site, Fetcher]]:
    """Yield (site, fetcher).

    Hostnames with routes resolve to 127.0.0.1 unless `dns` maps them elsewhere.
    """
    site = Site()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(site))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    records = dns or {}

    def resolve(host: str, port: int) -> list[str]:
        if host in records:
            return records[host]
        if any(h == host for h, _ in site.routes):
            return ["127.0.0.1"]
        raise OSError(f"NXDOMAIN {host}")

    backend = GuardedBackend(
        policy=loopback_or_public,
        resolver=resolve,
        inner=PortMapBackend(server.server_address[1]),
    )
    fetcher = Fetcher(
        user_agent="TestBot/1.0",
        max_bytes=max_bytes,
        timeout=timeout,
        max_redirects=3,
        host_interval=host_interval,
        backend=backend,
        host_concurrency=host_concurrency,
    )
    try:
        yield site, fetcher
    finally:
        fetcher.close()
        server.shutdown()
        server.server_close()
