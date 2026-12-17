"""Real Postgres and Redis in throwaway containers (Testcontainers), one pair per test session.

Each test gets an empty database and an empty Redis. Without Docker the whole level is skipped.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer
from testcontainers.core.docker_client import DockerClient

from incidentpilot.adapters.postgres import create_engine, migrate
from incidentpilot.adapters.postgres.engine import downgrade

POSTGRES_IMAGE = "pgvector/pgvector:pg16"  # Postgres 16 with the pgvector extension (IP-18)
REDIS_IMAGE = "redis:7-alpine"


@dataclass(frozen=True)
class Services:
    database_url: str
    redis_url: str


def docker_available() -> bool:
    try:
        DockerClient().client.ping()
    except Exception:
        return False
    return True


@pytest.fixture(scope="session")
def services() -> Iterator[Services]:
    if not docker_available():
        pytest.skip("integration tests need Docker")
    with (
        PostgresContainer(POSTGRES_IMAGE, driver=None) as postgres,
        RedisContainer(REDIS_IMAGE) as redis,
    ):
        host, port = redis.get_container_host_ip(), redis.get_exposed_port(6379)
        yield Services(postgres.get_connection_url(), f"redis://{host}:{port}/0")


@pytest.fixture
async def engine(services: Services) -> AsyncIterator[AsyncEngine]:
    """An engine on a freshly migrated, empty schema."""
    engine = create_engine(services.database_url)
    await downgrade(engine)
    await migrate(engine)
    yield engine
    await engine.dispose()


@pytest.fixture
async def redis(services: Services) -> AsyncIterator[Redis]:
    client = Redis.from_url(services.redis_url)
    await client.flushdb()
    yield client
    await client.aclose()


async def table_names(engine: AsyncEngine) -> set[str]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text("select tablename from pg_tables where schemaname = 'public'")
        )
        return {row[0] for row in rows}
