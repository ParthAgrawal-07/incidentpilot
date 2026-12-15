"""RedisRunQueue against a real Redis: the shared contract plus the key layout."""

import asyncio
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from incidentpilot.adapters.redis_queue import RedisRunQueue
from tests.support.contracts import TTL, Advance, RunQueueContract


class TestRedisRunQueue(RunQueueContract):
    @pytest.fixture
    def queue(self, redis: Redis) -> RedisRunQueue:
        return RedisRunQueue(redis, prefix="test")

    @pytest.fixture
    def advance(self) -> Advance:
        return asyncio.sleep


async def test_keys_live_under_the_prefix_and_leases_expire(redis: Redis) -> None:
    queue = RedisRunQueue(redis, prefix="ip")
    run_id = uuid4()
    await queue.enqueue(run_id)
    assert await redis.lrange("ip:pending", 0, -1) == [str(run_id).encode()]
    claim = await queue.claim(TTL, wait_s=0)
    assert claim is not None
    assert await redis.lrange("ip:processing", 0, -1) == [str(run_id).encode()]
    assert await redis.get(f"ip:lease:{run_id}") == claim.token.encode()
    assert 0 < await redis.pttl(f"ip:lease:{run_id}") <= TTL * 1000
    await queue.complete(claim)
    assert await redis.exists("ip:pending", "ip:processing", f"ip:lease:{run_id}") == 0


async def test_queues_with_different_prefixes_do_not_share_work(redis: Redis) -> None:
    await RedisRunQueue(redis, prefix="one").enqueue(uuid4())
    assert await RedisRunQueue(redis, prefix="two").claim(TTL, wait_s=0) is None


async def test_many_workers_never_claim_the_same_run(redis: Redis) -> None:
    queue = RedisRunQueue(redis, prefix="race")
    ids = [uuid4() for _ in range(50)]
    for run_id in ids + ids[:10]:  # ten runs are queued twice
        await queue.enqueue(run_id)

    async def worker() -> list[str]:
        mine = []
        while (claim := await queue.claim(5, wait_s=0.05)) is not None:
            mine.append(str(claim.run_id))
        return mine

    claimed = [
        run for batch in await asyncio.gather(*(worker() for _ in range(8))) for run in batch
    ]
    assert sorted(claimed) == sorted(str(run_id) for run_id in ids)


async def test_recover_never_takes_a_run_that_is_being_claimed(redis: Redis) -> None:
    queue = RedisRunQueue(redis, prefix="gap")
    for _ in range(200):
        await queue.enqueue(uuid4())
    recovered: list[object] = []

    async def claimer() -> None:
        while await queue.claim(5, wait_s=0) is not None:
            await asyncio.sleep(0)

    async def recoverer() -> None:
        for _ in range(200):
            recovered.extend(await queue.recover())
            await asyncio.sleep(0)

    await asyncio.gather(claimer(), claimer(), recoverer())
    assert recovered == []


def test_the_polling_interval_must_be_positive(redis: Redis) -> None:
    with pytest.raises(ValueError, match="longer than 0 s"):
        RedisRunQueue(redis, poll_s=0)
