"""FlagStore on Postgres (ADR-0060): one row per flag that someone set."""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.tables import feature_flags
from incidentpilot.domain.flags import Flag


class PostgresFlagStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def read(self) -> Mapping[Flag, bool]:
        async with self._engine.begin() as db:
            rows = (await db.execute(select(feature_flags.c.name, feature_flags.c.enabled))).all()
        return {Flag(row.name): row.enabled for row in rows if row.name in set(Flag)}

    async def write(self, flag: Flag, on: bool | None) -> None:
        async with self._engine.begin() as db:
            if on is None:
                await db.execute(delete(feature_flags).where(feature_flags.c.name == flag))
                return
            row = insert(feature_flags).values(name=flag.value, enabled=on)
            await db.execute(
                row.on_conflict_do_update(
                    index_elements=[feature_flags.c.name],
                    set_={"enabled": on, "changed_at": func.now()},
                )
            )
