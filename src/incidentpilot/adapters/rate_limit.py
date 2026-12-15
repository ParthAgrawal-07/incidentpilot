"""Client-side rate limiting: a token bucket, and one pair of buckets per model.

Providers cap requests per minute (RPM) and tokens per minute (TPM). Waiting here before a
call is cheaper than being refused with HTTP 429 and backing off afterwards.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

EPSILON = 1e-9
"""Float slack: a shortfall smaller than this counts as none, so waits always end."""


class TokenBucket:
    """Holds up to ``capacity`` units and refills at ``refill_per_s``.

    ``acquire(n)`` waits until n units are available, then takes them. Waiters are served in
    arrival order, so a large request is not starved by a stream of small ones.
    """

    def __init__(
        self,
        capacity: float,
        refill_per_s: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if capacity <= 0:
            msg = "the bucket must hold more than 0 units"
            raise ValueError(msg)
        if refill_per_s <= 0:
            msg = "the bucket must refill faster than 0 units per second"
            raise ValueError(msg)
        self.capacity = capacity
        self.refill_per_s = refill_per_s
        self._monotonic = monotonic
        self._sleep = sleep
        self._level = capacity
        self._updated = monotonic()
        self._lock = asyncio.Lock()

    @classmethod
    def per_minute(
        cls,
        limit: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> TokenBucket:
        """A bucket allowing ``limit`` units a minute, all of which may be used at once."""
        return cls(limit, limit / 60, monotonic=monotonic, sleep=sleep)

    @property
    def level(self) -> float:
        """Units available right now."""
        self._refill()
        return self._level

    async def acquire(self, amount: float = 1) -> float:
        """Take ``amount`` units, waiting as needed. Returns the seconds spent waiting."""
        if amount <= 0:
            return 0.0
        if amount > self.capacity:
            msg = f"cannot take {amount} units from a bucket that holds {self.capacity}"
            raise ValueError(msg)
        waited = 0.0
        async with self._lock:
            self._refill()
            while amount - self._level > EPSILON:
                delay = (amount - self._level) / self.refill_per_s
                await self._sleep(delay)
                waited += delay
                self._refill()
            self._level = max(self._level - amount, 0.0)
        return waited

    def drain(self) -> None:
        """Empty the bucket, e.g. after the provider said we are over the limit."""
        self._refill()
        self._level = 0.0

    def _refill(self) -> None:
        now = self._monotonic()
        self._level = min(self.capacity, self._level + (now - self._updated) * self.refill_per_s)
        self._updated = now


@dataclass(frozen=True)
class RateLimits:
    """A model's limits: requests and tokens per minute."""

    requests_per_minute: int
    tokens_per_minute: int


class ModelRateLimiter:
    """One request bucket and one token bucket per model."""

    def __init__(
        self,
        limits: Mapping[str, RateLimits],
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._buckets = {
            model: (
                TokenBucket.per_minute(lim.requests_per_minute, monotonic=monotonic, sleep=sleep),
                TokenBucket.per_minute(lim.tokens_per_minute, monotonic=monotonic, sleep=sleep),
            )
            for model, lim in limits.items()
        }

    async def acquire(self, model: str, tokens: int) -> float:
        """Wait for one request slot and ``tokens`` tokens (capped at the per-minute limit).

        A model with no limits configured is not throttled. Returns the seconds waited.
        """
        buckets = self._buckets.get(model)
        if buckets is None:
            return 0.0
        requests, token_bucket = buckets
        waited = await requests.acquire(1)
        waited += await token_bucket.acquire(min(tokens, token_bucket.capacity))
        return waited

    def penalise(self, model: str) -> None:
        """The provider refused us: stop sending to this model until the buckets refill."""
        buckets = self._buckets.get(model)
        if buckets is not None:
            for bucket in buckets:
                bucket.drain()
