"""RedisIdempotencyStore against a real Redis: the shared contract plus the key layout."""

import asyncio

import pytest
from redis.asyncio import Redis

from incidentpilot.adapters.redis_idempotency import RedisIdempotencyStore
from tests.support.contracts import TTL, Advance, IdempotencyStoreContract


class TestRedisIdempotencyStore(IdempotencyStoreContract):
    @pytest.fixture
    def idem(self, redis: Redis) -> RedisIdempotencyStore:
        return RedisIdempotencyStore(redis, prefix="test")

    @pytest.fixture
    def advance(self) -> Advance:
        return asyncio.sleep


async def test_keys_live_under_the_prefix_with_an_expiry(redis: Redis) -> None:
    idem = RedisIdempotencyStore(redis, prefix="ip:idem")
    await idem.remember("run:abc", "value", TTL)
    assert await redis.get("ip:idem:run:abc") == b"value"
    assert 0 < await redis.pttl("ip:idem:run:abc") <= TTL * 1000
