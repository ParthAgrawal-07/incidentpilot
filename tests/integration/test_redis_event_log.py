"""RedisRunEventLog against a real Redis: the shared contract plus the key layout."""

from uuid import uuid4

import pytest
from redis.asyncio import Redis

from incidentpilot.adapters.redis_event_log import PREFIX, RedisRunEventLog
from tests.support.contracts import RunEventLogContract, started


class TestRedisRunEventLog(RunEventLogContract):
    @pytest.fixture
    def log(self, redis: Redis) -> RedisRunEventLog:
        # XADD's approximate trim keeps whole nodes, so a cap of 5 keeps more than 5.
        return RedisRunEventLog(redis, max_events=5)


async def test_one_stream_per_run_with_an_expiry(redis: Redis) -> None:
    run = uuid4()
    log = RedisRunEventLog(redis, ttl_s=60)
    await log.publish(started(run, 0))
    assert await redis.type(f"{PREFIX}{run}") == b"stream"
    assert 0 < await redis.pttl(f"{PREFIX}{run}") <= 60_000


async def test_a_bad_entry_is_skipped(redis: Redis) -> None:
    run = uuid4()
    log = RedisRunEventLog(redis)
    await redis.xadd(f"{PREFIX}{run}", {"event": "not json"})
    await log.publish(started(run, 1))
    assert [e.event for e in await log.read(run)] == [started(run, 1)]
