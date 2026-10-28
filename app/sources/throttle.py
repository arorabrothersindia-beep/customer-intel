"""Politeness for the opt-in logged-out scrapers: one request per platform every 3-5 seconds,
exponential backoff on HTTP 429, and a per-platform cut-off after repeated blocks.

State is per worker process. A platform that keeps answering 429 or a login wall is left alone
until the cool-down ends; its profiles are recorded as unavailable, not as errors.
"""

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


class RateLimitedError(Exception):
    """HTTP 429 or an equivalent "slow down" answer from the platform."""


class BlockedError(Exception):
    """A login wall or 403 for logged-out access: counts toward the cut-off, never retried."""


class PlatformPausedError(Exception):
    """The platform is cut off after repeated 429s or blocks; no request was made."""


@dataclass
class _State:
    last_request: float = float("-inf")
    strikes: int = 0  # consecutive 429s or blocks
    paused_until: float = float("-inf")


class PlatformGate:
    def __init__(
        self,
        *,
        min_interval: float = 3.0,
        max_interval: float = 5.0,
        max_retries: int = 2,
        backoff_base: float = 30.0,
        strikes_to_pause: int = 3,
        pause_seconds: float = 6 * 3600,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.min_interval, self.max_interval = min_interval, max_interval
        self.max_retries, self.backoff_base = max_retries, backoff_base
        self.strikes_to_pause, self.pause_seconds = strikes_to_pause, pause_seconds
        self._clock, self._sleep, self._jitter = clock, sleep, jitter
        self._states: dict[str, _State] = {}
        self._lock = threading.Lock()

    def _state(self, platform: str) -> _State:
        return self._states.setdefault(platform, _State())

    def paused(self, platform: str) -> bool:
        return self._clock() < self._state(platform).paused_until

    def call[T](self, platform: str, request: Callable[[], T]) -> T:
        """Run `request` politely. Raises PlatformPausedError, RateLimitedError (after the
        retries) or BlockedError; anything else the request raises passes through."""
        for attempt in range(self.max_retries + 1):
            with self._lock:
                state = self._state(platform)
                if self._clock() < state.paused_until:
                    raise PlatformPausedError(platform)
                wait = state.last_request + self._jitter(self.min_interval, self.max_interval)
                delay = wait - self._clock()
                if delay > 0:
                    self._sleep(delay)
                state.last_request = self._clock()
            try:
                result = request()
            except RateLimitedError:
                if self._strike(platform) or attempt == self.max_retries:
                    raise
                self._sleep(self.backoff_base * 2**attempt)
                continue
            except BlockedError:
                self._strike(platform)
                raise
            with self._lock:
                self._state(platform).strikes = 0
            return result
        raise AssertionError("unreachable")  # the loop always returns or raises

    def _strike(self, platform: str) -> bool:
        """Count a 429/block; True when this one pauses the platform."""
        with self._lock:
            state = self._state(platform)
            state.strikes += 1
            if state.strikes >= self.strikes_to_pause:
                state.paused_until = self._clock() + self.pause_seconds
                state.strikes = 0
                return True
            return False
