"""Feature flags on real Postgres (ADR-0060)."""

from __future__ import annotations

import pytest
from pydantic import SecretStr
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.audit import PostgresAuditLog
from incidentpilot.adapters.postgres.flags import PostgresFlagStore
from incidentpilot.adapters.postgres.tables import feature_flags as table
from incidentpilot.bootstrap import feature_flags
from incidentpilot.config import Settings
from incidentpilot.domain.flags import DEFAULTS, Flag
from tests.integration.conftest import Services

pytestmark = pytest.mark.integration


async def test_flags_are_kept_until_they_go_back_to_the_default(engine: AsyncEngine) -> None:
    store = PostgresFlagStore(engine)
    assert await store.read() == {}
    for on in (False, True, False):
        await store.write(Flag.DEMO, on)
        assert await store.read() == {Flag.DEMO: on}
    async with engine.begin() as db:  # a flag of a newer or older release
        await db.execute(insert(table).values(name="long_gone", enabled=False))
    assert await store.read() == {Flag.DEMO: False}
    await store.write(Flag.DEMO, None)
    assert await store.read() == {}


async def test_a_change_from_the_command_line_is_audited(
    engine: AsyncEngine, services: Services
) -> None:
    settings = Settings(_env_file=None, database_url=SecretStr(services.database_url))
    assert await feature_flags(settings=settings) == {f: (on, False) for f, on in DEFAULTS.items()}
    after = await feature_flags((Flag.SIGN_UP, False), settings)
    assert after[Flag.SIGN_UP] == (False, True)
    (event,) = await PostgresAuditLog(engine).recent(10)
    assert (event.actor, event.target, event.detail) == ("command line", "flag:sign_up", "off")
