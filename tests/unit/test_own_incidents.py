"""People's own incidents (ADR-0072): private, on their own key, and nothing left behind."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.material_tools import MaterialTools
from incidentpilot.adapters.memory import InMemoryEventSink, InMemoryFlagStore, InMemoryRunEventLog
from incidentpilot.adapters.redis_run_material import RedisRunMaterialStore
from incidentpilot.api import create_app
from incidentpilot.api.flags import FeatureFlags
from incidentpilot.api.incidents import OWN, OwnIncidents
from incidentpilot.api.service import QueueFullError
from incidentpilot.bootstrap import material_handlers
from incidentpilot.config import Settings
from incidentpilot.domain.accounts import StartedRun
from incidentpilot.domain.flags import DEFAULTS, Flag
from incidentpilot.domain.llm import LLMError
from incidentpilot.domain.material import LOGS_SOURCE, Material
from incidentpilot.domain.plans import ALLOWANCES, Plan
from incidentpilot.domain.ports.run_keys import RunKeyGoneError
from incidentpilot.domain.ports.run_material import RunMaterialGoneError
from incidentpilot.domain.run import RunStatus, StepResult
from incidentpilot.domain.tools import ToolCallError, UnknownToolError
from incidentpilot.orchestrator import DagScheduler, Worker
from incidentpilot.orchestrator.own_key import OwnKeyHandlers
from tests.unit.test_accounts import ADA, Site, join
from tests.unit.test_live_demo import NOW
from tests.unit.test_own_key import KEY, SECRET, FakeRedis
from tests.unit.test_own_key import store as key_store

SECRET_LINE = "password=hunter2hunter2"  # noqa: S105 - a test value
LOGS = f"""{NOW:%Y-%m-%d %H:%M:%S} ERROR charge failed {SECRET_LINE}
payments | {NOW:%Y-%m-%d %H:%M:%S} ERROR fee must be between 0 and 100"""
BODY: dict[str, Any] = {
    "title": "Checkout fails",
    "service": "Checkout",
    "started_at": NOW.isoformat(),
    "summary": "Ask ada@example.org, every payment is refused",
    "calls": ["Payments"],
    "logs": LOGS,
    "groq_api_key": KEY,
}


class Open(Site):
    """A site with own incidents switched on."""

    def __init__(
        self, *, accepted: bool = True, per_day: int = 10, our_key: bool = False, free: int = 0
    ) -> None:
        super().__init__()
        self.redis = FakeRedis()
        self.flags = InMemoryFlagStore()
        self.flags.flags[Flag.OWN_INCIDENTS] = True
        runs = self.env.runs
        runs.own_keys, runs.events = key_store(self.redis), InMemoryRunEventLog()
        runs.flags = FeatureFlags(self.flags, fresh_s=0)
        self.materials = RedisRunMaterialStore(self.redis, SECRET)  # type: ignore[arg-type]

        async def check(key: SecretStr) -> bool:
            assert key.get_secret_value() == KEY
            return accepted

        self.incidents = OwnIncidents(
            runs,
            self.store,
            self.materials,
            check,
            per_day=per_day,
            our_key=our_key,
            free_per_day=free,
        )
        app = create_app(runs, accounts=self.accounts, incidents=self.incidents)
        self.transport = httpx.ASGITransport(app=app)

    def finish(self, run_id: str) -> None:
        run = self.env.store.runs[UUID(run_id)]
        done = run.model_copy(update={"status": RunStatus.SUCCEEDED})
        self.env.store.runs[run.id] = done


@pytest.fixture
def site() -> Open:
    return Open()


@pytest.fixture
async def ada(site: Open) -> AsyncIterator[httpx.AsyncClient]:
    async with site.browser() as browser:
        await join(browser, ADA)
        yield browser


async def start(browser: httpx.AsyncClient, **other: Any) -> httpx.Response:
    return await browser.post("/v1/account/incidents", json={**BODY, **other})


async def test_it_starts_a_private_run_in_the_persons_history(
    site: Open, ada: httpx.AsyncClient
) -> None:
    assert (await ada.get("/v1/account")).json()["own_incidents"] is True
    started = await start(ada)
    assert started.status_code == 202
    run_id = started.json()["run_id"]
    run = (await ada.get(f"/v1/runs/{run_id}")).json()
    assert run["private"] is True
    (entry,) = (await ada.get("/v1/account/runs", params={"preset": OWN})).json()
    assert (entry["run_id"], entry["title"]) == (run_id, "Checkout fails")
    async with site.browser() as stranger:
        assert (await stranger.get(f"/v1/runs/{run_id}")).status_code == 404


async def test_nothing_given_is_stored_in_the_clear(site: Open, ada: httpx.AsyncClient) -> None:
    run_id = UUID((await start(ada)).json()["run_id"])
    held = b"".join(site.redis.data.values())
    for secret in (KEY.encode(), SECRET_LINE.encode(), b"fee must be"):
        assert secret not in held
    assert all(ttl > 0 for ttl in site.redis.ttl.values())
    saved = site.env.store.runs[run_id].model_dump_json()
    assert "fee must be" not in saved  # the material is not part of the run
    assert "ada@example.org" not in saved  # nor what the title and summary give away
    material = await site.materials.get(run_id)
    assert material is not None
    assert (material.service, material.calls, material.logs) == ("checkout", ("payments",), LOGS)


async def test_it_needs_an_account_and_the_flag(site: Open, ada: httpx.AsyncClient) -> None:
    assert DEFAULTS[Flag.OWN_INCIDENTS] is False
    async with site.browser() as stranger:
        assert (await stranger.get("/v1/site")).json() == {
            "own_incidents": True,
            "free_first": False,
        }
        assert (await start(stranger)).status_code == 401
    del site.flags.flags[Flag.OWN_INCIDENTS]
    off = await start(ada)
    assert (off.status_code, off.json()["type"].split(":")[-1]) == (404, "incidents-off")
    assert (await ada.get("/v1/account")).json()["own_incidents"] is False
    assert (await ada.get("/v1/site")).json() == {"own_incidents": False, "free_first": False}
    assert not site.env.store.runs


async def test_a_server_without_it_says_so() -> None:
    site = Site()
    async with site.browser() as browser:
        await join(browser, ADA)
        assert (await browser.get("/v1/account")).json()["own_incidents"] is False
        assert (await start(browser)).status_code == 404


async def test_one_at_a_time_and_so_many_a_day() -> None:
    site = Open(per_day=2)
    async with site.browser() as browser:
        await join(browser, ADA)
        first = (await start(browser)).json()["run_id"]
        assert (await start(browser)).status_code == 409
        site.finish(first)
        site.finish((await start(browser)).json()["run_id"])
        assert (await start(browser)).status_code == 429
        site.env.clock.time += timedelta(days=1)
        assert (await start(browser, started_at=NOW.isoformat())).status_code == 202


def put_on(site: Open, plan: Plan) -> None:
    (person,) = site.store.accounts.values()
    site.store.accounts[person.id] = person.model_copy(update={"plan": plan})


async def test_a_plan_has_so_many_a_month(site: Open, ada: httpx.AsyncClient) -> None:
    free = ALLOWANCES[Plan.FREE].per_month
    (person,) = site.store.accounts.values()
    for n in range(free - 1):
        old = StartedRun(run_id=uuid4(), preset=OWN, started_at=NOW - timedelta(days=n))
        await site.store.add_run(person.id, old)
    await site.store.add_run(
        person.id, StartedRun(run_id=uuid4(), preset=OWN, started_at=NOW - timedelta(days=40))
    )
    demo = StartedRun(run_id=uuid4(), preset="charges-fail", started_at=NOW)
    await site.store.add_run(person.id, demo)
    told = (await ada.get("/v1/account/plan")).json()
    assert told == {
        "plan": "free",
        "per_month": free,
        "used": free - 1,
        "free": False,
        "key_needed": True,
    }
    site.finish((await start(ada)).json()["run_id"])
    over = await start(ada)
    assert (over.status_code, over.json()["type"].split(":")[-1]) == (429, "plan-limit")
    put_on(site, Plan.PRO)
    assert (await start(ada)).status_code == 202


async def test_a_paid_plan_needs_no_key_where_the_server_pays() -> None:
    for our_key, plan, status in (
        (True, Plan.PRO, 202),
        (True, Plan.FREE, 422),
        (False, Plan.PRO, 422),
    ):
        site = Open(our_key=our_key)
        async with site.browser() as browser:
            await join(browser, ADA)
            put_on(site, plan)
            answer = await start(browser, groq_api_key=None)
            assert answer.status_code == status, (our_key, plan)
            if status == 422:
                assert answer.json()["type"].endswith("key-needed")
                continue
            assert site.env.runs.own_keys is not None
            assert await site.env.runs.own_keys.get(UUID(answer.json()["run_id"])) is None


async def test_the_first_one_is_free_and_needs_no_key() -> None:
    site = Open(free=3)
    async with site.browser() as browser:
        assert (await browser.get("/v1/site")).json()["free_first"] is True
        await join(browser, ADA)
        told = (await browser.get("/v1/account/plan")).json()
        assert (told["free"], told["key_needed"]) == (True, False)
        first = await start(browser, groq_api_key=None)
        assert first.status_code == 202
        run_id = first.json()["run_id"]
        assert site.env.runs.own_keys is not None
        assert await site.env.runs.own_keys.get(UUID(run_id)) is None
        site.finish(run_id)
        told = (await browser.get("/v1/account/plan")).json()
        assert (told["free"], told["key_needed"]) == (False, True)
        second = await start(browser, groq_api_key=None)
        assert (second.status_code, second.json()["type"].split(":")[-1]) == (422, "key-needed")
        assert (await start(browser)).status_code == 202


async def test_the_free_ones_of_a_day_are_shared_by_everyone() -> None:
    site = Open(free=1)
    async with site.browser() as ada, site.browser() as bob:
        await join(ada, ADA)
        await join(bob, {"email": "bob@example.org", "password": ADA["password"]})
        assert (await start(ada, groq_api_key=None)).status_code == 202
        late = await start(bob, groq_api_key=None)
        assert (late.status_code, late.json()["type"].split(":")[-1]) == (429, "free-taken")
        assert (await bob.get("/v1/account/plan")).json()["free"] is True  # still to come
        assert (await start(bob)).status_code == 202  # with an own key


async def test_a_free_one_that_did_not_start_is_given_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Open(free=1)
    async with site.browser() as browser:
        await join(browser, ADA)
        whole = site.env.runs.start

        async def full(*_: Any, **__: Any) -> None:
            raise QueueFullError

        monkeypatch.setattr(site.env.runs, "start", full)
        assert (await start(browser, groq_api_key=None)).status_code == 503
        monkeypatch.setattr(site.env.runs, "start", whole)
        assert (await start(browser, groq_api_key=None)).status_code == 202


async def test_signing_in_again_keeps_the_plan(site: Open, ada: httpx.AsyncClient) -> None:
    put_on(site, Plan.TEAM)
    await ada.post("/v1/auth/login", json=ADA)
    assert (await ada.get("/v1/account/plan")).json()["plan"] == "team"
    del site.flags.flags[Flag.OWN_INCIDENTS]
    assert (await ada.get("/v1/account/plan")).status_code == 404


async def test_a_refused_key_starts_nothing_and_still_counts() -> None:
    site = Open(accepted=False, per_day=1)
    async with site.browser() as browser:
        await join(browser, ADA)
        refused = await start(browser)
        assert (refused.status_code, refused.json()["type"].split(":")[-1]) == (422, "key-refused")
        assert (await start(browser)).status_code == 429
    assert not site.env.store.runs
    assert not [name for name in site.redis.data if "material" in name]


async def test_groq_being_down_is_said(site: Open, ada: httpx.AsyncClient) -> None:
    async def down(_: SecretStr) -> bool:
        raise httpx.ConnectError("no route")

    site.incidents._key_check = down
    answer = await start(ada)
    assert (answer.status_code, answer.json()["type"].split(":")[-1]) == (503, "key-check-failed")


async def test_a_full_queue_is_said(site: Open, ada: httpx.AsyncClient) -> None:
    await site.env.queue.enqueue(uuid4())
    site.env.runs.most_waiting = 1
    answer = await start(ada)
    assert (answer.status_code, answer.headers["retry-after"]) == (503, "60")


@pytest.mark.parametrize(
    "wrong",
    [
        {"logs": " \n"},
        {"groq_api_key": "sk-something-else"},
        {"title": "x"},
        {"started_at": "2026-12-19T12:00:00"},  # no time zone
        {"started_at": (NOW + timedelta(hours=1)).isoformat()},
        {"started_at": (NOW - timedelta(days=61)).isoformat()},
        {"calls": [f"s{n}" for n in range(7)]},
        {"logs": "x" * 200_001},
        {"url": "http://169.254.169.254/"},
    ],
)
async def test_what_cannot_be_investigated_is_refused(
    site: Open, ada: httpx.AsyncClient, wrong: dict[str, Any]
) -> None:
    answer = await start(ada, **wrong)
    assert answer.status_code == 422
    assert KEY not in answer.text
    assert not site.env.store.runs


def own(**other: Any) -> Material:
    base = {"service": "checkout", "calls": ("payments",), "started_at": NOW, "logs": LOGS}
    return Material.model_validate({**base, **other})


async def test_the_tools_answer_from_the_material_only() -> None:
    table = f"time,error rate,p95 latency,queue\n{NOW:%Y-%m-%d %H:%M:%S},0.4,2,7"
    changes = f"{NOW - timedelta(minutes=5):%Y-%m-%d %H:%M:%S} new fee rule\nturned on the cache"
    tools = MaterialTools(own(metrics=table, changes=changes))
    assert {tool.name for tool in await tools.list_tools()} >= {"search_logs", "query_metrics"}

    levels = await tools.call("search_logs", {"logql": '{service="checkout", level=~"error"}'})
    (line,) = levels.items
    assert levels.source == LOGS_SOURCE
    assert line.summary.startswith("checkout: ")
    words = await tools.call("search_logs", {"logql": '{service="checkout"} |~ "error"'})
    assert words.items == ()  # shown by the first question already

    shown = []
    for promql in (
        'sum(rate(http_requests_total{service="checkout",status=~"5.."}[1m]))',
        'http_request_duration_seconds_bucket{service="checkout"}',
        'up{service="checkout"}',
        'process_resident_memory_bytes{service="checkout"}',
    ):
        result = await tools.call("query_metrics", {"promql": promql})
        shown.append([item.summary.split('"')[1] for item in result.items])
    assert shown == [["error rate"], ["p95 latency"], ["queue"], []]

    found = await tools.call("recent_commits", {"service": "checkout", "since": ""})
    dated, undated = found.items
    assert dated.citation_id.startswith("commit:")
    assert undated.citation_id.startswith("change:")
    assert undated.summary.endswith("(no time given)")
    assert (await tools.call("search_runbooks", {"query": "x"})).items == ()
    with pytest.raises(UnknownToolError):
        await tools.call("search_code", {"query": "x"})
    with pytest.raises(ToolCallError):
        await tools.call("search_logs", {"logql": "{}"})


async def test_quiet_logs_are_shown_as_they_are() -> None:
    tools = MaterialTools(own(logs=f"{NOW:%Y-%m-%d %H:%M:%S} INFO started\nplain"))
    result = await tools.call(
        "search_logs", {"logql": '{service="checkout"} |~ "error"', "limit": 9}
    )
    assert "show no errors" in result.query
    assert len(result.items) == 1


async def test_a_long_log_is_cut_to_the_lines_nearest_the_start() -> None:
    lines = [f"{NOW + timedelta(seconds=n):%Y-%m-%d %H:%M:%S} ERROR n{n}" for n in range(200)]
    tools = MaterialTools(own(logs="\n".join(lines)))
    result = await tools.call(
        "search_logs", {"logql": '{service="checkout", level=~"error"}', "limit": 50}
    )
    assert result.truncated
    assert len(result.items) == 50
    assert result.items[-1].summary.endswith("n0")


async def test_a_private_step_never_reads_the_servers_systems() -> None:
    redis, run_id = FakeRedis(), uuid4()
    materials = RedisRunMaterialStore(redis, SECRET)  # type: ignore[arg-type]
    built: list[Material | None] = []

    async def answer(_: object) -> StepResult:
        return StepResult(output={"by": "own"})

    async def server(_: object) -> StepResult:
        raise AssertionError("the server's own systems were read")

    def build(_: SecretStr | None, material: Material | None) -> Any:
        built.append(material)
        return {"planner": answer}

    keys = key_store(redis)
    step = OwnKeyHandlers({"planner": server}, keys, build, materials).handlers()["planner"]  # type: ignore[dict-item]
    private = type("Step", (), {"inputs": {"private": True}})()
    ctx: Any = type("Ctx", (), {"run_id": run_id, "step": private})()
    with pytest.raises(RunMaterialGoneError):
        await step(ctx)
    await materials.put(run_id, own())
    await keys.put(run_id, SecretStr(KEY))
    assert (await step(ctx)).output == {"by": "own"}
    assert built == [own()]
    await materials.forget(run_id)
    with pytest.raises(RunMaterialGoneError):
        await step(ctx)


async def test_from_the_form_to_the_report(site: Open, ada: httpx.AsyncClient) -> None:
    """The whole way with a scripted model: the report cites the person's own log line, and the key
    and the material are gone when it is there."""
    run_id = (await start(ada)).json()["run_id"]
    asked: list[str] = []

    def reply(request: Any) -> dict[str, Any] | LLMError:
        text = request.messages[-1].content
        asked.append(text)
        found = [
            part.split('"')[0] for part in text.split('"id": "')[1:] if part.startswith("log:")
        ]
        if not found or "claims" not in request.schema_.model_fields:
            return LLMError("no scripted answer")
        claim = {"claim": "The fee setting is wrong.", "citations": found[:1], "confidence": 0.9}
        return {"summary": "A wrong fee.", "claims": [{**claim, "category": "config"}]}

    keys, materials = site.env.runs.own_keys, site.materials
    assert keys is not None
    settings = Settings(_env_file=None, fix_enabled=True)
    sink = InMemoryEventSink()

    def build(key: SecretStr | None, material: Material | None) -> Any:
        assert key is not None
        assert material is not None
        return material_handlers(material, FakeLLM(responder=reply), sink, site.env.clock, settings)

    default = dict.fromkeys(build(SecretStr(KEY), own()))
    handlers = OwnKeyHandlers(default, keys, build, materials).handlers()  # type: ignore[arg-type]
    store = site.env.store

    async def forget(which: UUID) -> None:
        await keys.forget(which)
        await materials.forget(which)

    worker = Worker(
        site.env.queue, store, DagScheduler(handlers, store, sink, site.env.clock), forget=forget
    )
    ended = await worker.run_once()
    assert ended is not None
    assert ended.is_terminal
    report = (await ada.get(f"/v1/runs/{run_id}/report")).json()
    evidence = json.dumps(report)
    assert LOGS_SOURCE in evidence
    assert "hunter2" not in evidence + "".join(asked)  # the guardrails read it first
    with pytest.raises(RunKeyGoneError):
        await keys.get(UUID(run_id))
    with pytest.raises(RunMaterialGoneError):
        await materials.get(UUID(run_id))
