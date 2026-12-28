"""Feature flags (ADR-0060): what switching something off changes, and what it must not."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from incidentpilot.__main__ import main
from incidentpilot.adapters.memory import InMemoryFlagStore
from incidentpilot.api.flags import FeatureFlags
from incidentpilot.bootstrap import feature_flags
from incidentpilot.config import Settings
from incidentpilot.domain.flags import DEFAULTS, Flag
from tests.unit.test_accounts import ADA, Site


class CountingStore(InMemoryFlagStore):
    def __init__(self) -> None:
        super().__init__()
        self.reads = 0
        self.down = False

    async def read(self) -> Mapping[Flag, bool]:
        self.reads += 1
        if self.down:
            raise ConnectionError
        return await super().read()


async def test_everything_is_as_deployed_until_someone_changes_it() -> None:
    assert set(DEFAULTS) == set(Flag)
    for flags in (FeatureFlags(), FeatureFlags(InMemoryFlagStore())):
        assert {flag: await flags.is_on(flag) for flag in Flag} == DEFAULTS


async def test_a_change_arrives_within_ten_seconds_and_default_takes_it_back() -> None:
    now, store = [0.0], CountingStore()
    flags = FeatureFlags(store, monotonic=lambda: now[0])
    assert await flags.is_on(Flag.SIGN_UP)
    await store.write(Flag.SIGN_UP, on=False)
    now[0] = 9.9
    assert await flags.is_on(Flag.SIGN_UP)
    assert store.reads == 1  # a busy page does not ask the database every time
    now[0] = 10.0
    assert not await flags.is_on(Flag.SIGN_UP)
    assert await flags.is_on(Flag.DEMO)
    await store.write(Flag.SIGN_UP, on=None)
    now[0] = 20.0
    assert await flags.is_on(Flag.SIGN_UP)


async def test_a_database_that_is_down_does_not_switch_anything_back_on() -> None:
    now, store = [0.0], CountingStore()
    flags = FeatureFlags(store, monotonic=lambda: now[0])
    await store.write(Flag.DEMO, on=False)
    assert not await flags.is_on(Flag.DEMO)
    store.down, now[0] = True, 60.0
    assert not await flags.is_on(Flag.DEMO)
    assert not await flags.is_on(Flag.DEMO)
    assert store.reads == 2  # and it is not asked again on every request


@pytest.fixture
def site() -> Site:
    return Site()


def switch(site: Site, **off: bool) -> None:
    store = InMemoryFlagStore()
    store.flags = {Flag(name): on for name, on in off.items()}
    site.env.runs.flags = FeatureFlags(store)


async def test_paused_sign_ups_stop_new_accounts_only(site: Site) -> None:
    async with site.browser() as browser:
        assert (await browser.post("/v1/auth/signup", json=ADA)).status_code == 202
        code = {"email": ADA["email"], "code": "123456"}
        switch(site, sign_up=False)
        refused = await browser.post("/v1/auth/signup", json={**ADA, "email": "new@example.org"})
        assert refused.status_code == 503
        assert refused.json()["type"].endswith(":sign-up-paused")
        assert (await browser.post("/v1/auth/confirm", json=code)).status_code == 204
        assert (await browser.post("/v1/auth/login", json=ADA)).status_code == 200


async def test_a_paused_demo_starts_nothing_and_says_why(site: Site) -> None:
    async with site.browser() as browser:
        switch(site, demo=False)
        started = await browser.post("/v1/demo/runs", json={"preset": "charges-fail"})
        assert started.status_code == 503
        assert (await browser.get("/v1/demo")).json()["type"].endswith(":demo-paused")
        assert not site.env.store.runs
        switch(site)
        assert (await browser.get("/v1/demo")).status_code == 200


async def test_changing_a_flag_needs_a_database() -> None:
    with pytest.raises(RuntimeError, match="INCIDENTPILOT_DATABASE_URL is not set"):
        await feature_flags(settings=Settings(_env_file=None, database_url=None))


def test_the_command_lists_and_changes_flags(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[Flag, bool | None] | None] = []

    async def fake(change: tuple[Flag, bool | None] | None) -> dict[Flag, tuple[bool, bool]]:
        asked.append(change)
        return {Flag.DEMO: (True, False), Flag.SIGN_UP: (False, True)}

    # Real log lines would stay on for every later test, on a stream that pytest has closed.
    logs: list[str] = []
    monkeypatch.setattr("incidentpilot.bootstrap.logs", logs.append)
    monkeypatch.setattr("incidentpilot.bootstrap.feature_flags", fake)
    assert main(["flags"]) == 0
    listed = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert listed == [["demo", "on", "default"], ["sign_up", "off", "changed"]]
    for to in ("off", "on", "default"):
        assert main(["flags", "sign_up", to]) == 0
    assert asked == [None, *((Flag.SIGN_UP, on) for on in (False, True, None))]
    assert logs == ["flags"] * 4
    for wrong in (["flags", "sign_up"], ["flags", "nonsense", "on"], ["flags", "demo", "maybe"]):
        with pytest.raises(SystemExit):
            main(wrong)
