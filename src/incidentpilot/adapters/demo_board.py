"""The live demo's board in Redis, and in memory for local mode and tests (ADR-0056)."""

from __future__ import annotations

import time
from collections.abc import Callable

from redis.asyncio import Redis


class RedisDemoBoard:
    """Shared by every API process, so a visitor sees the same demo whichever one answers."""

    def __init__(self, redis: Redis, key: str = "incidentpilot:demo:board") -> None:
        self._redis = redis
        self._key = key

    async def write(self, text: str, ttl_s: float) -> None:
        await self._redis.set(self._key, text, px=max(1, int(ttl_s * 1000)))

    async def read(self) -> str | None:
        text = await self._redis.get(self._key)
        return text.decode() if isinstance(text, bytes) else text


class InMemoryDemoBoard:
    """One process."""

    def __init__(self, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._held: tuple[str, float] | None = None

    async def write(self, text: str, ttl_s: float) -> None:
        self._held = (text, self._monotonic() + ttl_s)

    async def read(self) -> str | None:
        if self._held is None or self._held[1] <= self._monotonic():
            return None
        return self._held[0]
