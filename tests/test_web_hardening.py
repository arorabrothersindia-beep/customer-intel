import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.web.ratelimit import SlidingWindowLimiter


def test_sliding_window_allows_limit_then_waits() -> None:
    limiter = SlidingWindowLimiter(3, window_seconds=60)

    assert [limiter.hit("a", now=t) for t in (0, 1, 2)] == [None, None, None]
    assert limiter.hit("a", now=3) == pytest.approx(57)
    assert limiter.hit("b", now=3) is None  # other clients unaffected
    assert limiter.hit("a", now=60.5) is None  # first hit left the window


def test_idle_clients_are_swept() -> None:
    limiter = SlidingWindowLimiter(5, window_seconds=10)
    limiter.hit("old", now=0)
    limiter.hit("new", now=25)

    assert set(limiter._hits) == {"new"}  # pyright: ignore[reportPrivateUsage]


def test_writes_are_limited_and_reads_have_their_own_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_WRITES_PER_MINUTE", "3")
    monkeypatch.setenv("RATE_LIMIT_REQUESTS_PER_MINUTE", "6")
    get_settings.cache_clear()
    client = TestClient(create_app(), follow_redirects=False)

    writes = [client.post("/logout").status_code for _ in range(4)]
    assert writes == [303, 303, 303, 429]
    reads = [client.get("/login").status_code for _ in range(3)]
    assert reads == [200, 200, 429]  # 4 + 2 = 6 requests used the overall cap
    blocked = client.get("/login")
    assert int(blocked.headers["retry-after"]) >= 1
    assert blocked.headers["x-frame-options"] == "DENY"
    assert client.get("/healthz").status_code == 200  # probes never throttled


def test_security_headers_and_no_schema_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    get_settings.cache_clear()
    client = TestClient(create_app(), follow_redirects=False)
    response = client.get("/login")

    csp = response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp
    assert "object-src 'none'" in csp
    assert response.headers["cross-origin-opener-policy"] == "same-origin"
    assert "camera=()" in response.headers["permissions-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert "max-age=31536000" in response.headers["strict-transport-security"]
    for path in ("/api/v1/docs", "/api/v1/openapi.json", "/docs", "/openapi.json"):
        assert client.get(path).status_code == 404
