"""API rate limiting.

* :class:`TokenBucketLimiter` - in-process, thread-safe, bounded memory; per-process only (with
  N API replicas the effective limit is N x the configured one).
* :class:`RedisFixedWindowLimiter` - shared across replicas (``INCR`` + ``EXPIRE`` per key per
  minute window). If Redis is unreachable it **fails open to the local limiter** and logs, so a
  Redis outage degrades protection instead of taking the API down.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger("ragoptima.ratelimit")


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: float = 0.0


class RateLimiter(Protocol):
    def check(self, key: str) -> RateDecision: ...


class TokenBucketLimiter:
    def __init__(self, per_minute: int, burst: int, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 10_000) -> None:
        self.rate = per_minute / 60.0
        self.capacity = float(burst)
        self.per_minute = per_minute
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, key: str) -> RateDecision:
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.pop(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            allowed = tokens >= 1.0
            if allowed:
                tokens -= 1.0
            self._buckets[key] = (tokens, now)
            while len(self._buckets) > self._max_keys:
                self._buckets.popitem(last=False)
        if allowed:
            return RateDecision(True, self.per_minute, int(tokens))
        return RateDecision(False, self.per_minute, 0, retry_after=(1.0 - tokens) / self.rate)


class RedisFixedWindowLimiter:
    def __init__(self, client: Any, per_minute: int, fallback: RateLimiter,
                 prefix: str = "ragoptima:rl", clock: Callable[[], float] = time.time) -> None:
        self.client = client
        self.per_minute = per_minute
        self.fallback = fallback
        self.prefix = prefix
        self._clock = clock

    def check(self, key: str) -> RateDecision:
        window = int(self._clock() // 60)
        rkey = f"{self.prefix}:{key}:{window}"
        try:
            pipe = self.client.pipeline()
            pipe.incr(rkey)
            pipe.expire(rkey, 70)
            count = int(pipe.execute()[0])
        except Exception:  # noqa: BLE001 - any Redis failure degrades to local limiting
            log.warning("redis rate limiter unavailable; using the local limiter", exc_info=True)
            return self.fallback.check(key)
        if count <= self.per_minute:
            return RateDecision(True, self.per_minute, self.per_minute - count)
        return RateDecision(False, self.per_minute, 0, retry_after=60 - (self._clock() % 60))
