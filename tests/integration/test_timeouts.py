"""Calls to Postgres and Redis end after a while instead of hanging (ADR-0052)."""

from __future__ import annotations

import time
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import text

from incidentpilot.adapters.postgres import create_engine
from incidentpilot.adapters.redis_client import redis_client
from incidentpilot.adapters.redis_event_log import RedisRunEventLog
from tests.integration.conftest import Services


async def test_waiting_for_news_longer_than_the_timeout_is_not_an_error(
    services: Services,
) -> None:
    """A quiet run used to break its live event stream after redis-py's 5 seconds."""
    client = redis_client(services.redis_url, timeout_s=0.3, blocks_for_s=1.0)
    try:
        begun = time.monotonic()
        assert await RedisRunEventLog(client).read(uuid4(), wait_s=1.0) == []
        assert time.monotonic() - begun >= 0.9
    finally:
        await client.aclose()


async def test_a_redis_that_does_not_answer_is_an_error(services: Services, redis: Redis) -> None:
    client = redis_client(services.redis_url, timeout_s=0.2)
    try:
        await client.ping()
        await redis.client_pause(1500)
        with pytest.raises(RedisTimeoutError):
            await client.get("anything")
    finally:
        await redis.client_unpause()
        await client.aclose()


async def test_a_statement_that_takes_too_long_is_stopped_and_the_pool_still_works(
    services: Services,
) -> None:
    engine = create_engine(services.database_url, query_timeout_s=0.3)
    try:
        with pytest.raises(TimeoutError):
            async with engine.connect() as connection:
                await connection.execute(text("select pg_sleep(5)"))
        async with engine.connect() as connection:
            assert (await connection.execute(text("select 1"))).scalar() == 1
    finally:
        await engine.dispose()
