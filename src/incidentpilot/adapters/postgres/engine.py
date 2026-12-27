"""Engine creation and schema migration."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.resources import files

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, NullPool, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

_SYNC_PREFIXES = ("postgresql://", "postgres://", "postgresql+psycopg2://", "postgresql+psycopg://")


def async_url(url: str) -> str:
    """Point a Postgres URL at the asyncpg driver; other URLs are returned unchanged."""
    for prefix in _SYNC_PREFIXES:
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url.removeprefix(prefix)
    return url


CONNECT_TIMEOUT_S = 5.0
POOL_TIMEOUT_S = 10.0
QUERY_TIMEOUT_S = 15.0


def create_engine(
    url: str, *, pool_size: int = 5, query_timeout_s: float | None = QUERY_TIMEOUT_S
) -> AsyncEngine:
    """Async engine with connection health checks and time limits (ADR-0052).

    Connecting, waiting for a free connection and every statement fail after a while instead of
    hanging. The pool opens at most twice ``pool_size`` connections, so that three API processes and
    three workers together stay under Postgres's 100. ``query_timeout_s`` None is for batch jobs
    that read a lot at once.
    """
    return create_async_engine(
        async_url(url),
        pool_size=pool_size,
        max_overflow=pool_size,
        pool_pre_ping=True,
        pool_timeout=POOL_TIMEOUT_S,
        connect_args={"timeout": CONNECT_TIMEOUT_S, "command_timeout": query_timeout_s},
    )


@asynccontextmanager
async def _unhurried(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A transaction on a connection of its own to the same database, with no statement limit:
    building an index on a large table can take minutes."""
    own = create_async_engine(
        engine.url, poolclass=NullPool, connect_args={"timeout": CONNECT_TIMEOUT_S}
    )
    try:
        async with own.begin() as connection:
            yield connection
    finally:
        await own.dispose()


def alembic_config(url: str | None = None) -> Config:
    """Alembic config pointing at the migrations shipped inside this package."""
    config = Config()
    config.set_main_option("script_location", str(files(__package__) / "migrations"))
    if url is not None:
        config.set_main_option("sqlalchemy.url", async_url(url).replace("%", "%%"))
    return config


_MIGRATING = 5_560_056
"""The advisory lock held while migrating. Any number will do, as long as nothing else uses it."""


async def migrate(engine: AsyncEngine, revision: str = "head") -> None:
    """Upgrade the database to ``revision`` (default: the latest).

    One at a time: of several API processes that start together, one migrates and the others
    wait, then find nothing left to do (ADR-0056).
    """

    def upgrade(connection: Connection) -> None:
        config = alembic_config()
        config.attributes["connection"] = connection
        command.upgrade(config, revision)

    async with _unhurried(engine) as connection:
        await connection.execute(text("select pg_advisory_xact_lock(:lock)"), {"lock": _MIGRATING})
        await connection.run_sync(upgrade)


async def downgrade(engine: AsyncEngine, revision: str = "base") -> None:
    """Downgrade the database to ``revision`` (default: an empty schema)."""

    def run(connection: Connection) -> None:
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, revision)

    async with _unhurried(engine) as connection:
        await connection.run_sync(run)
