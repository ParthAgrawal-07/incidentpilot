"""RedisRequestCounter against a real Redis (ADR-0050)."""

import asyncio

import pytest
from redis.asyncio import Redis

from incidentpilot.adapters.request_counter import RedisRequestCounter
from tests.support.contracts import Advance, RequestCounterContract


class TestRedisRequestCounter(RequestCounterContract):
    @pytest.fixture
    def counter(self, redis: Redis) -> RedisRequestCounter:
        return RedisRequestCounter(redis, prefix="test")

    @pytest.fixture
    def advance(self) -> Advance:
        return asyncio.sleep


async def test_two_api_processes_share_the_count(redis: Redis) -> None:
    one, two = RedisRequestCounter(redis), RedisRequestCounter(redis)
    await one.hit("visitor", 30)
    assert (await two.hit("visitor", 30)).seen == 2


async def test_a_counter_that_lost_its_expiry_gets_one_again(redis: Redis) -> None:
    await redis.set("test:stuck", 7)
    count = await RedisRequestCounter(redis, prefix="test").hit("stuck", 30)
    assert count.seen == 8
    assert 0 < await redis.pttl("test:stuck") <= 30_000
