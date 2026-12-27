"""Worker heartbeats in Redis, in a file, and in memory for local mode and tests (ADR-0049).

Redis keys: ``{prefix}:{worker_id}`` with an expiry. A crashed worker's key simply expires. The file
is for the container's own health check (ADR-0062): a stuck worker stops touching it.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from redis.asyncio import Redis

from incidentpilot.domain.ports.heartbeat import Heartbeats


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


class FileHeartbeats:
    """Touches a file with every beat, before the shared store hears of it: while Redis is away the
    worker is still alive, and restarting it would not help."""

    def __init__(self, path: Path, shared: Heartbeats) -> None:
        self._path = path
        self._shared = shared

    async def beat(self, worker_id: str, ttl_s: float) -> None:
        self._path.touch()
        await self._shared.beat(worker_id, ttl_s)

    async def gone(self, worker_id: str) -> None:
        self._path.unlink(missing_ok=True)
        await self._shared.gone(worker_id)

    async def alive(self) -> list[str]:
        return await self._shared.alive()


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
