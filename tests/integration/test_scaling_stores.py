"""Heartbeats in real Redis and the readiness probe on real Postgres (ADR-0049)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.demo_board import RedisDemoBoard
from incidentpilot.adapters.heartbeats import RedisHeartbeats
from incidentpilot.adapters.postgres.engine import downgrade, migrate
from incidentpilot.adapters.redis_idempotency import RedisIdempotencyStore
from incidentpilot.api.salt import shared_salt
from incidentpilot.bootstrap import ping_postgres
from tests.support.contracts import Advance, DemoBoardContract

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


class TestRedisDemoBoard(DemoBoardContract):
    @pytest.fixture
    def board(self, redis: Redis) -> RedisDemoBoard:
        return RedisDemoBoard(redis)

    @pytest.fixture
    def advance(self) -> Advance:
        return asyncio.sleep


async def test_api_processes_that_start_together_migrate_once(engine: AsyncEngine) -> None:
    await downgrade(engine)
    await asyncio.gather(*(migrate(engine) for _ in range(4)))
    async with engine.connect() as connection:
        assert await connection.scalar(text("select count(*) from alembic_version")) == 1


async def test_postgres_answers_the_readiness_probe(engine: AsyncEngine) -> None:
    await ping_postgres(engine)
