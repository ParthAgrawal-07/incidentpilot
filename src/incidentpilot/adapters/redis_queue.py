"""Redis RunQueue: a reliable list queue with one lease key per claimed run.

Keys (with a configurable prefix):
    {prefix}:pending        list of run ids waiting for a worker
    {prefix}:processing     list of run ids a worker has taken (until completed or released)
    {prefix}:lease:{run_id} the holder's token, with an expiry (SET NX PX)
    {prefix}:lost           hash: how often a run's lease expired, until the run is completed

Claiming moves a run pending -> processing and sets its lease in one Lua script, so ``recover``
never sees a claimed run without its lease. If a worker dies, its lease expires and ``recover``
moves the run back. Renew, complete, release and recover are scripts too, so each checks the
token and changes the lists in one step. A blocking move cannot run inside a script, so
waiting for work is by polling (every ``poll_s``). Keys are built from one prefix, so this
needs a single Redis node (not Redis Cluster).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, cast
from uuid import UUID, uuid4

from redis.asyncio import Redis

from incidentpilot.domain.ports.run_queue import Claim

# KEYS: pending, processing, lost. ARGV: lease key prefix, token, ttl in ms.
_CLAIM = """
local run_id = redis.call('LMOVE', KEYS[1], KEYS[2], 'LEFT', 'RIGHT')
if not run_id then
    return false
end
if redis.call('SET', ARGV[1] .. run_id, ARGV[2], 'NX', 'PX', ARGV[3]) then
    return {run_id, tonumber(redis.call('HGET', KEYS[3], run_id) or '0')}
end
-- Another worker holds this run (it was queued twice): drop this copy only.
redis.call('LREM', KEYS[2], 1, run_id)
return false
"""

_RENEW = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('PEXPIRE', KEYS[1], ARGV[2])
end
return 0
"""

# KEYS: lease, processing, pending, lost. ARGV: token, run id, 1 to put the run back first in line.
_FINISH = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return 0
end
redis.call('DEL', KEYS[1])
redis.call('LREM', KEYS[2], 1, ARGV[2])
if ARGV[3] == '1' then
    redis.call('LPUSH', KEYS[3], ARGV[2])
else
    redis.call('HDEL', KEYS[4], ARGV[2])
end
return 1
"""

# KEYS: processing, pending, lost. ARGV: lease key prefix.
_RECOVER = """
local moved = {}
for _, run_id in ipairs(redis.call('LRANGE', KEYS[1], 0, -1)) do
    if redis.call('EXISTS', ARGV[1] .. run_id) == 0 then
        redis.call('LREM', KEYS[1], 1, run_id)
        redis.call('RPUSH', KEYS[2], run_id)
        redis.call('HINCRBY', KEYS[3], run_id, 1)
        table.insert(moved, run_id)
    end
end
return moved
"""


def _ms(seconds: float) -> int:
    return max(1, round(seconds * 1000))


class RedisRunQueue:
    """RunQueue on one Redis node. Safe to share between many workers and processes."""

    def __init__(
        self, redis: Redis, prefix: str = "incidentpilot:runs", *, poll_s: float = 0.1
    ) -> None:
        if poll_s <= 0:
            msg = "the polling interval must be longer than 0 s"
            raise ValueError(msg)
        self._redis = redis
        self._poll_s = poll_s
        self._pending = f"{prefix}:pending"
        self._processing = f"{prefix}:processing"
        self._lease_prefix = f"{prefix}:lease:"
        self._lost = f"{prefix}:lost"
        self._claim = redis.register_script(_CLAIM)
        self._renew = redis.register_script(_RENEW)
        self._finish = redis.register_script(_FINISH)
        self._recover = redis.register_script(_RECOVER)

    def _lease(self, run_id: UUID | str) -> str:
        return f"{self._lease_prefix}{run_id}"

    async def enqueue(self, run_id: UUID) -> None:
        await self._redis.rpush(self._pending, str(run_id))

    async def claim(self, ttl_s: float, wait_s: float) -> Claim | None:
        deadline = time.monotonic() + wait_s
        while True:
            token = uuid4().hex
            raw = await self._claim(
                keys=[self._pending, self._processing, self._lost],
                args=[self._lease_prefix, token, _ms(ttl_s)],
            )
            if raw:
                run_id, lost = cast("list[Any]", raw)
                return Claim(run_id=UUID(_text(run_id)), token=token, lost=int(lost))
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            await asyncio.sleep(min(self._poll_s, left))

    async def renew(self, claim: Claim, ttl_s: float) -> bool:
        renewed = await self._renew(
            keys=[self._lease(claim.run_id)], args=[claim.token, _ms(ttl_s)]
        )
        return bool(renewed)

    async def complete(self, claim: Claim) -> bool:
        return await self._end(claim, put_back=False)

    async def release(self, claim: Claim) -> bool:
        return await self._end(claim, put_back=True)

    async def recover(self) -> list[UUID]:
        moved = await self._recover(
            keys=[self._processing, self._pending, self._lost], args=[self._lease_prefix]
        )
        return [UUID(_text(run_id)) for run_id in cast("list[Any]", moved)]

    async def waiting(self) -> int:
        return await self._redis.llen(self._pending)

    async def _end(self, claim: Claim, *, put_back: bool) -> bool:
        keys = [self._lease(claim.run_id), self._processing, self._pending, self._lost]
        args = [claim.token, str(claim.run_id), "1" if put_back else "0"]
        return bool(await self._finish(keys=keys, args=args))


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)
