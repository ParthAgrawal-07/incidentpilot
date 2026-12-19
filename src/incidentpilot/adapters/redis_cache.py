"""Redis Cache (IP-27): shared by the API and every worker, entries expire in Redis."""

from __future__ import annotations

from redis.asyncio import Redis


def _text(raw: bytes | str) -> str:
    return raw.decode() if isinstance(raw, bytes) else raw


class RedisCache:
    """Values under ``<prefix>:v:<key>`` with a PX expiry; counters in the hash
    ``<prefix>:counters``, so every process adds to the same totals."""

    def __init__(self, redis: Redis, prefix: str = "incidentpilot:cache") -> None:
        self._redis = redis
        self._prefix = prefix

    async def get(self, key: str) -> str | None:
        raw = await self._redis.get(f"{self._prefix}:v:{key}")
        return None if raw is None else _text(raw)

    async def put(self, key: str, value: str, ttl_s: float) -> None:
        if ttl_s <= 0:
            return
        await self._redis.set(f"{self._prefix}:v:{key}", value, px=max(1, int(ttl_s * 1000)))

    async def count(self, name: str) -> None:
        await self._redis.hincrby(f"{self._prefix}:counters", name, 1)

    async def counters(self) -> dict[str, int]:
        raw = await self._redis.hgetall(f"{self._prefix}:counters")
        return {_text(k): int(v) for k, v in raw.items()}
