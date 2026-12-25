"""Request counters in Redis, and in memory for local mode and tests (ADR-0050).

Redis keys: ``{prefix}:{key}``, a number that expires with its window, so nothing has to be
cleaned up. Counting and setting the expiry are one script: a crash between the two would
otherwise leave a counter that never resets and locks a visitor out for good.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from redis.asyncio import Redis

from incidentpilot.domain.ports.request_counter import Count

# KEYS: the counter. ARGV: the window in ms. Returns the count and the ms left.
_HIT = """
local seen = redis.call('INCR', KEYS[1])
local left = redis.call('PTTL', KEYS[1])
if left < 0 then
    redis.call('PEXPIRE', KEYS[1], ARGV[1])
    left = tonumber(ARGV[1])
end
return {seen, left}
"""


class RedisRequestCounter:
    """Shared by every API process, so a visitor has one count however many there are."""

    def __init__(self, redis: Redis, prefix: str = "incidentpilot:rate") -> None:
        self._prefix = prefix
        self._hit = redis.register_script(_HIT)

    async def hit(self, key: str, window_s: float) -> Count:
        seen, left_ms = await self._hit(
            keys=[f"{self._prefix}:{key}"], args=[max(1, int(window_s * 1000))]
        )
        return Count(int(seen), int(left_ms) / 1000)


class InMemoryRequestCounter:
    """One process. Holds at most ``max_keys`` windows, so made-up addresses cannot fill memory."""

    def __init__(
        self, *, max_keys: int = 10_000, monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        if max_keys < 1:
            msg = "max_keys must be at least 1"
            raise ValueError(msg)
        self._windows: dict[str, tuple[int, float]] = {}
        self._max = max_keys
        self._monotonic = monotonic

    async def hit(self, key: str, window_s: float) -> Count:
        now = self._monotonic()
        seen, ends = self._windows.get(key, (0, now + window_s))
        if ends <= now:
            seen, ends = 0, now + window_s
        if key not in self._windows and len(self._windows) >= self._max:
            self._windows = {k: w for k, w in self._windows.items() if w[1] > now}
            if len(self._windows) >= self._max:
                del self._windows[min(self._windows, key=lambda k: self._windows[k][1])]
        self._windows[key] = (seen + 1, ends)
        return Count(seen + 1, ends - now)
