"""Heartbeats in real Redis and the readiness probe on real Postgres (ADR-0049)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.heartbeats import RedisHeartbeats
from incidentpilot.adapters.redis_idempotency import RedisIdempotencyStore
from incidentpilot.api.salt import shared_salt
from incidentpilot.bootstrap import ping_postgres

pytestmark = pytest.mark.integration


async def test_heartbeats_expire_and_can_be_removed(redis: Redis) -> None:
    beats = RedisHeartbeats(redis, prefix="test:worker")
    await beats.beat("w2", 0.2)
    await beats.beat("w1", 30)
    assert await beats.alive() == ["w1", "w2"]
    await asyncio.sleep(0.4)
    assert await beats.alive() == ["w1"]
    await beats.gone("w1")
    assert await beats.alive() == []


async def test_two_api_processes_share_one_salt(redis: Redis) -> None:
    now = datetime(2026, 12, 20, tzinfo=UTC)
    one, two = RedisIdempotencyStore(redis), RedisIdempotencyStore(redis)
    assert await shared_salt(one, "auth", now) == await shared_salt(two, "auth", now)


async def test_postgres_answers_the_readiness_probe(engine: AsyncEngine) -> None:
    await ping_postgres(engine)
