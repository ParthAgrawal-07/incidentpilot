"""Private investigations (ADR-0071): only the person who started one can tell that it exists."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
import pytest

from incidentpilot.adapters.memory import InMemoryRunEventLog
from incidentpilot.api import create_app
from incidentpilot.api.service import QueueFullError
from incidentpilot.domain.accounts import StartedRun
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.memory import past_incident
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.notify import notice_of
from incidentpilot.domain.plan import planning_graph
from incidentpilot.domain.run import Run, RunStatus
from tests.unit.test_accounts import ADA, Site, join
from tests.unit.test_live_demo import NOW

BOB = {"email": "bob@example.org", "password": ADA["password"]}
ALERT = Alert(
    name="Checkout is down", service="checkout", severity=Severity.CRITICAL, starts_at=NOW
)
ROUTES = ("", "/report", "/report.md", "/events")


async def private_run(site: Site, browser: httpx.AsyncClient) -> UUID:
    """A finished private run of the person signed in to this browser."""
    email = (await browser.get("/v1/account")).json()["email"]
    (owner,) = [a.id for a in site.store.accounts.values() if a.email == email]

    async def prepare(run_id: UUID) -> None:
        assert run_id not in site.env.store.runs  # it is the owner's before anyone can read it
        mine = StartedRun(run_id=run_id, preset="own", started_at=NOW)
        await site.store.add_run(owner, mine)

    started = await site.env.runs.start(ALERT, f"own:{uuid4()}", private=True, prepare=prepare)
    run = started.run.model_copy(update={"status": RunStatus.SUCCEEDED})
    site.env.store.runs[run.id] = run
    return run.id


@pytest.fixture
def site() -> Site:
    site = Site()
    site.env.runs.events = InMemoryRunEventLog()
    return site


@pytest.fixture
async def ada(site: Site) -> AsyncIterator[httpx.AsyncClient]:
    async with site.browser() as browser:
        await join(browser, ADA)
        yield browser


@pytest.fixture
async def bob(site: Site) -> AsyncIterator[httpx.AsyncClient]:
    async with site.browser() as browser:
        await join(browser, BOB)
        yield browser


@pytest.mark.parametrize("route", ROUTES)
async def test_only_the_owner_can_read_it(
    site: Site, ada: httpx.AsyncClient, bob: httpx.AsyncClient, route: str
) -> None:
    run_id = await private_run(site, ada)
    assert (await ada.get(f"/v1/runs/{run_id}{route}")).status_code == 200
    async with site.browser() as stranger:
        for other in (bob, stranger):
            refused = await other.get(f"/v1/runs/{run_id}{route}")
            unknown = await other.get(f"/v1/runs/{uuid4()}{route}")
            assert refused.status_code == unknown.status_code == 404
            # The same answer as for a run that does not exist, but for the id asked for.
            same = {**unknown.json(), "detail": None, "instance": None}
            assert {**refused.json(), "detail": None, "instance": None} == same
            assert "checkout" not in refused.text.lower()


async def test_a_private_run_is_never_kept_by_a_cache(site: Site, ada: httpx.AsyncClient) -> None:
    run_id = await private_run(site, ada)
    for route in ("", "/report", "/report.md"):
        answer = await ada.get(f"/v1/runs/{run_id}{route}")
        assert answer.headers["cache-control"] == "private, no-store"
    assert (await ada.get(f"/v1/runs/{run_id}")).json()["private"] is True


async def test_signing_out_or_taking_it_off_the_history(site: Site, ada: httpx.AsyncClient) -> None:
    run_id = await private_run(site, ada)
    removed = await ada.post("/v1/account/runs/remove", json={"run_id": str(run_id)})
    assert removed.status_code == 204
    assert (await ada.get(f"/v1/runs/{run_id}")).status_code == 200  # still hers
    await ada.post("/v1/auth/logout")
    assert (await ada.get(f"/v1/runs/{run_id}")).status_code == 404


async def test_without_accounts_nobody_can_read_it(site: Site, ada: httpx.AsyncClient) -> None:
    run_id = await private_run(site, ada)
    transport = httpx.ASGITransport(app=create_app(site.env.runs))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        assert (await client.get(f"/v1/runs/{run_id}")).status_code == 404


async def test_ordinary_runs_stay_readable_by_their_link(site: Site) -> None:
    run = (await site.env.runs.start(ALERT, "k")).run
    async with site.browser() as stranger:
        answer = await stranger.get(f"/v1/runs/{run.id}")
    assert answer.json()["private"] is False
    assert "cache-control" not in answer.headers


async def test_no_run_starts_when_it_could_not_be_prepared(site: Site) -> None:
    async def prepare(_: UUID) -> None:
        raise QueueFullError

    with pytest.raises(QueueFullError):
        await site.env.runs.start(ALERT, "k", private=True, prepare=prepare)
    assert not site.env.store.runs
    assert (await site.env.runs.start(ALERT, "k")).created  # the key was given back


def test_nothing_about_it_reaches_other_peoples_runs_or_channels() -> None:
    graph = planning_graph(ALERT, private=True)
    run = Run.create(graph, created_at=NOW).model_copy(update={"status": RunStatus.FAILED})
    shown = Run.create(planning_graph(ALERT), created_at=NOW)
    shown = shown.model_copy(update={"status": RunStatus.FAILED})
    assert notice_of(shown) is not None
    assert notice_of(run) is None
    assert past_incident(run.model_copy(update={"status": RunStatus.SUCCEEDED})) is None


@pytest.mark.parametrize(
    ("mark", "private"), [(True, True), (False, False), ("no", True), (None, True)]
)
def test_a_damaged_mark_hides_the_run(mark: bool | str | None, private: bool) -> None:
    graph = TaskGraph.of(Step(id="plan", action="planner", inputs={"private": mark}))
    assert Run.create(graph, created_at=NOW).private is private
