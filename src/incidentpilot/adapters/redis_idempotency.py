"""Redis IdempotencyStore: one key per request key, set with NX and an expiry.

Keys: ``{prefix}:{key}``. ``remember`` is a single ``SET NX PX ... GET`` round trip, so of
two API instances racing on one key exactly one wins.
"""

from __future__ import annotations

from typing import cast

from redis.asyncio import Redis

# KEYS: the key. ARGV: the value.
_FORGET = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


class RedisIdempotencyStore:
    def __init__(self, redis: Redis, prefix: str = "incidentpilot:idem") -> None:
        self._redis = redis
        self._prefix = prefix
        self._forget = redis.register_script(_FORGET)

    def _key(self, key: str) -> str:
        return f"{self._prefix}:{key}"

    async def remember(self, key: str, value: str, ttl_s: float) -> str | None:
        ttl_ms = max(1, int(ttl_s * 1000))
        previous = await self._redis.set(self._key(key), value, nx=True, px=ttl_ms, get=True)
        if previous is None:
            return None
        raw = cast(bytes | str, previous)
        return raw.decode() if isinstance(raw, bytes) else raw

    async def forget(self, key: str, value: str) -> None:
        await self._forget(keys=[self._key(key)], args=[value])
