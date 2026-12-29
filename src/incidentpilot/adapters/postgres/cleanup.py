"""Clears away rows that nothing reads any more (ADR-0069). The workers do this once a day."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import Text, cast, delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.tables import account_runs, runs, sessions, step_results
from incidentpilot.domain.run import TERMINAL_STATUSES

logger = logging.getLogger(__name__)

RUNS_AT_ONCE = 200
"""Small batches, so that no lock is held for long."""


async def clean_up(engine: AsyncEngine, now: datetime, *, keep_runs_days: int = 0) -> None:
    """Delete sessions that have ended, finished runs older than ``keep_runs_days`` that are in
    nobody's history (0 keeps them all), and step results whose run is gone, for example because
    its owner deleted their account."""
    old = 0
    if keep_runs_days > 0:
        while found := await _delete_runs(engine, now - timedelta(days=keep_runs_days)):
            old += found
    run_of_the_key = func.split_part(step_results.c.key, ":", 1)
    async with engine.begin() as db:
        ended = await db.execute(delete(sessions).where(sessions.c.expires_at <= now))
        left_over = await db.execute(
            delete(step_results).where(
                # A result is only written after its run was saved. The hour is for good measure.
                step_results.c.created_at < now - timedelta(hours=1),
                ~exists().where(cast(runs.c.id, Text) == run_of_the_key),
            )
        )
    logger.info(
        "cleared away %d ended sessions, %d old runs and %d step results of runs that are gone",
        ended.rowcount,
        old,
        left_over.rowcount,
    )


async def _delete_runs(engine: AsyncEngine, before: datetime) -> int:
    done = [status.value for status in TERMINAL_STATUSES]
    some = (
        select(runs.c.id)
        .where(
            runs.c.status.in_(done),
            runs.c.updated_at < before,
            ~exists().where(account_runs.c.run_id == runs.c.id),
        )
        .limit(RUNS_AT_ONCE)
    )
    async with engine.begin() as db:
        return (await db.execute(delete(runs).where(runs.c.id.in_(some)))).rowcount
