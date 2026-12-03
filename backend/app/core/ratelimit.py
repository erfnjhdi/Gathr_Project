"""Sliding-window rate limiter, kept in this process's memory.

Per-process on purpose: it needs no extra service. With N API processes the effective limit
is N times higher, which still blunts brute force and runaway clients. Move the counters to
a shared store (Redis) if exact global limits ever matter.
"""

import math
import threading
import time
from collections import deque
from collections.abc import Callable

PURGE_EVERY = 1000  # calls between sweeps of keys that went quiet


class RateLimited(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


class RateLimiter:
    def __init__(
        self,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._calls = 0

    def check(self, key: str) -> None:
        """Count one request for `key`. Raises RateLimited when the window is already full."""
        now = self.clock()
        with self._lock:
            self._calls += 1
            if self._calls % PURGE_EVERY == 0:
                self._purge(now)
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                retry = math.ceil(hits[0] + self.window - now)
                raise RateLimited(max(1, retry))  # refused requests do not extend the block
            hits.append(now)

    def _purge(self, now: float) -> None:
        cutoff = now - self.window
        stale = [k for k, hits in self._hits.items() if not hits or hits[-1] <= cutoff]
        for key in stale:
            del self._hits[key]
