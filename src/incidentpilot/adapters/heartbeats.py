"""Worker heartbeats in Redis, and in memory for local mode and tests (ADR-0049).

Redis keys: ``{prefix}:{worker_id}`` with an expiry. A crashed worker's key simply expires.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from redis.asyncio import Redis


class RedisHeartbeats:
    def __init__(self, redis: Redis, prefix: str = "incidentpilot:worker") -> None:
        self._redis = redis
        self._prefix = prefix

    async def beat(self, worker_id: str, ttl_s: float) -> None:
        await self._redis.set(f"{self._prefix}:{worker_id}", "1", px=max(1, int(ttl_s * 1000)))

    async def gone(self, worker_id: str) -> None:
        await self._redis.delete(f"{self._prefix}:{worker_id}")

    async def alive(self) -> list[str]:
        start = len(self._prefix) + 1
        found = []
        async for key in self._redis.scan_iter(match=f"{self._prefix}:*", count=100):
            name = key.decode() if isinstance(key, bytes) else str(key)
            found.append(name[start:])
        return sorted(found)


class InMemoryHeartbeats:
    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._until: dict[str, float] = {}
        self._monotonic = monotonic

    async def beat(self, worker_id: str, ttl_s: float) -> None:
        self._until[worker_id] = self._monotonic() + ttl_s

    async def gone(self, worker_id: str) -> None:
        self._until.pop(worker_id, None)

    async def alive(self) -> list[str]:
        now = self._monotonic()
        return sorted(w for w, until in self._until.items() if until > now)
