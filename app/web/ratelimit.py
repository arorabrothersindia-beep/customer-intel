"""Per-client request limits (sliding window, in process).

R1 runs one web process, so counters live in memory. Several web replicas would each
allow the full rate; move the counters to Postgres or Redis before scaling out (D40).
"""

import threading
import time
from collections import deque


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._last_sweep = float("-inf")

    def hit(self, key: str, now: float | None = None) -> float | None:
        """Count one request. Returns None when allowed, else seconds until a slot frees up."""
        now = time.monotonic() if now is None else now
        cutoff = now - self.window
        with self._lock:
            if now - self._last_sweep > self.window:
                self._sweep(cutoff)
                self._last_sweep = now
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(hits[0] - cutoff, 1.0)
            hits.append(now)
            return None

    def _sweep(self, cutoff: float) -> None:
        """Drop idle clients so memory stays bounded."""
        for key in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
            del self._hits[key]
