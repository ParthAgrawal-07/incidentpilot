"""Alembic environment. Runs on a connection handed in by ``migrate()`` or, from the alembic
CLI, on a new async engine for ``sqlalchemy.url`` or INCIDENTPILOT_DATABASE_URL."""

import asyncio
import os

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

from incidentpilot.adapters.postgres.engine import async_url
from incidentpilot.adapters.postgres.tables import metadata

config = context.config


def database_url() -> str:
    url = config.get_main_option("sqlalchemy.url") or os.getenv("INCIDENTPILOT_DATABASE_URL")
    if not url:
        msg = "set INCIDENTPILOT_DATABASE_URL (or sqlalchemy.url) to run migrations"
        raise RuntimeError(msg)
    return async_url(url)


def run_on(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = create_async_engine(database_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(run_on)
        await connection.commit()
    await engine.dispose()


if context.is_offline_mode():
    context.configure(url=database_url(), target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
elif (handed_in := config.attributes.get("connection")) is not None:
    run_on(handed_in)
else:
    asyncio.run(run_online())
