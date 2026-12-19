"""RedisCache against a real Redis: values expire, counters are shared (IP-27)."""

import asyncio

from redis.asyncio import Redis

from incidentpilot.adapters.redis_cache import RedisCache


async def test_values_expire_and_live_under_the_prefix(redis: Redis) -> None:
    cache = RedisCache(redis, prefix="t")
    assert await cache.get("k") is None
    await cache.put("k", "v", 0.2)
    assert await cache.get("k") == "v"
    assert 0 < await redis.pttl("t:v:k") <= 200
    await asyncio.sleep(0.3)
    assert await cache.get("k") is None
    await cache.put("z", "v", 0)
    assert await redis.exists("t:v:z") == 0


async def test_counters_are_shared_by_every_client(redis: Redis) -> None:
    a, b = RedisCache(redis, prefix="t"), RedisCache(redis, prefix="t")
    await a.count("tool_hit")
    await b.count("tool_hit")
    await b.count("llm_miss")
    assert await a.counters() == {"tool_hit": 2, "llm_miss": 1}
