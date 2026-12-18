"""Human approval of a tested fix (IP-16): the approve and reject routes and what they do."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import (
    InMemoryIdempotencyStore,
    InMemoryRunQueue,
    InMemoryStateStore,
)
from incidentpilot.agents.planner import Planner
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.api import RunService, create_app
from incidentpilot.api.approvals import (
    ChangeRequestFailedError,
    FixesDisabledError,
    FixReview,
    NotWaitingError,
)
from incidentpilot.api.problems import PROBLEM_JSON
from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.findings import RootCauseCategory
from incidentpilot.domain.fix import (
    FIX_ACTION,
    ChangeRequestKind,
    Decision,
    FixProposal,
    SandboxResult,
)
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.review import RootCauseReport
from incidentpilot.domain.run import Run, RunStatus, StepState, StepStatus
from tests.support.fixes import (
    BROKEN,
    FIXED,
    GOOD_DIFF,
    SERVICE_FILE,
    FakeChangeRequests,
    FakeCodebase,
    workspace,
)
from tests.unit.test_incident_memory import SpyMemory

NOW = datetime(2026, 12, 16, 19, 0, tzinfo=UTC)
TOKEN = SecretStr("approval-test-token-0123456789")
AUTH = {"Authorization": f"Bearer {TOKEN.get_secret_value()}"}
PROPOSAL = FixProposal(
    service="payments", diff=GOOD_DIFF, rationale="Remove the sleep.", files=(SERVICE_FILE,)
)


class Clock:
    def now(self) -> datetime:
        return NOW


ALERT = Alert(
    name="HighLatency",
    service="payments",
    severity=Severity.WARNING,
    summary="payments is slow",
    starts_at=NOW,
)
REPORT = RootCauseReport(
    root_cause="a sleep in the payments handler",
    service="payments",
    category=RootCauseCategory.CODE_CHANGE,
    confidence=0.9,
)


def waiting_run(*, failed_step: bool = False, diagnosed: bool = False) -> Run:
    """A run whose tested fix waits for a decision; ``diagnosed`` adds an alert and a report,
    so the decided run can become a past incident."""
    alert: dict[str, Any] = {"alert": ALERT.model_dump(mode="json")} if diagnosed else {}
    graph = TaskGraph.of(
        Step(id="logs", action="logs", inputs=alert),
        Step(id="metrics", action="metrics"),
        Step(id="critic-fix", action=FIX_ACTION, depends_on=frozenset({"logs"})),
    )
    run = Run.create(graph, created_at=NOW).move_to(RunStatus.RUNNING)
    report: dict[str, Any] = {"report": REPORT.to_json()} if diagnosed else {}
    run = run.with_step("logs", StepState(status=StepStatus.SUCCEEDED, attempts=1, output=report))
    metrics = StepStatus.FAILED if failed_step else StepStatus.SUCCEEDED
    run = run.with_step("metrics", StepState(status=metrics, attempts=1))
    fix = StepState(
        status=StepStatus.SUCCEEDED,
        attempts=1,
        needs_approval=True,
        output={
            "summary": "Proposed a fix.",
            "status": "tested",
            "tested_digest": workspace().digest(PROPOSAL.diff),
            "proposal": PROPOSAL.model_dump(mode="json"),
            "sandbox": SandboxResult(passed=True, exit_code=0, output="1 passed").model_dump(
                mode="json"
            ),
        },
    )
    return run.with_step("critic-fix", fix).move_to(RunStatus.WAITING_APPROVAL, "waits")


class Env:
    def __init__(self, fixes: FixReview | None, memory: IncidentMemory | None = None) -> None:
        self.store = InMemoryStateStore()
        self.idem = InMemoryIdempotencyStore()
        self.service = RunService(
            Planner(FakeLLM(), PromptRegistry()),
            ServiceCatalog.of(ServiceInfo(name="payments")),
            self.store,
            InMemoryRunQueue(),
            self.idem,
            Clock(),
            fixes=fixes,
            memory=memory,
        )

    async def saved(self, run: Run) -> Run:
        await self.store.save_run(run)
        return run


@pytest.fixture
def changes() -> FakeChangeRequests:
    return FakeChangeRequests()


@pytest.fixture
def env(changes: FakeChangeRequests) -> Env:
    return Env(FixReview(FakeCodebase(), changes))


# ---- the use case --------------------------------------------------------------------------------


async def test_approving_opens_a_change_request_with_the_tested_patch(
    env: Env, changes: FakeChangeRequests
) -> None:
    run = await env.saved(waiting_run())
    done = await env.service.decide(run.id, Decision.APPROVED, "parth", "looks right")
    assert done.status is RunStatus.SUCCEEDED
    assert done.reason is None
    assert done.approval is not None
    assert done.approval.decision is Decision.APPROVED
    assert done.approval.approver == "parth"
    assert done.approval.decided_at == NOW
    assert done.approval.step_id == "critic-fix"
    assert done.approval.change_request is not None
    assert done.approval.change_request.kind is ChangeRequestKind.GITHUB_PR
    (request,) = changes.opened
    assert request.run_id == run.id
    assert request.base_files == {SERVICE_FILE: BROKEN}
    assert request.patched_files == {SERVICE_FILE: FIXED}
    assert request.comment == "looks right"
    assert await env.store.load_run(run.id) == done


async def test_an_approved_run_is_remembered_as_human_confirmed(
    changes: FakeChangeRequests,
) -> None:
    spy = SpyMemory()
    env = Env(FixReview(FakeCodebase(), changes), memory=spy)
    run = await env.saved(waiting_run(diagnosed=True))
    await env.service.decide(run.id, Decision.APPROVED, "parth")
    (incident,) = spy.remembered
    assert incident.id == f"incident:{run.id}"
    assert incident.root_cause == REPORT.root_cause
    assert incident.provenance == "human"


async def test_a_rejected_run_is_remembered_as_critic_verified(
    changes: FakeChangeRequests,
) -> None:
    spy = SpyMemory()
    env = Env(FixReview(FakeCodebase(), changes), memory=spy)
    run = await env.saved(waiting_run(diagnosed=True))
    await env.service.decide(run.id, Decision.REJECTED, "parth")
    assert [i.provenance for i in spy.remembered] == ["critic"]


async def test_a_memory_failure_does_not_undo_the_decision(
    changes: FakeChangeRequests, caplog: pytest.LogCaptureFixture
) -> None:
    env = Env(FixReview(FakeCodebase(), changes), memory=SpyMemory(RuntimeError("index down")))
    run = await env.saved(waiting_run(diagnosed=True))
    done = await env.service.decide(run.id, Decision.APPROVED, "parth")
    assert done.status is RunStatus.SUCCEEDED
    assert await env.store.load_run(run.id) == done
    assert "could not remember run" in caplog.text


async def test_rejecting_ends_the_run_and_changes_nothing(
    env: Env, changes: FakeChangeRequests
) -> None:
    run = await env.saved(waiting_run())
    done = await env.service.decide(run.id, Decision.REJECTED, "parth")
    assert done.status is RunStatus.SUCCEEDED
    assert done.approval is not None
    assert done.approval.change_request is None
    assert changes.opened == []


async def test_a_run_with_a_failed_step_ends_partial_and_keeps_its_reason(env: Env) -> None:
    run = await env.saved(waiting_run(failed_step=True))
    done = await env.service.decide(run.id, Decision.REJECTED, "parth")
    assert done.status is RunStatus.PARTIAL
    assert done.reason == "waits"


async def test_only_one_decision_is_ever_accepted(env: Env) -> None:
    run = await env.saved(waiting_run())
    await env.service.decide(run.id, Decision.REJECTED, "parth")
    with pytest.raises(NotWaitingError):
        await env.service.decide(run.id, Decision.APPROVED, "someone else")


async def test_two_decisions_at_once_let_exactly_one_through(env: Env) -> None:
    run = await env.saved(waiting_run())
    results = await asyncio.gather(
        env.service.decide(run.id, Decision.APPROVED, "a"),
        env.service.decide(run.id, Decision.REJECTED, "b"),
        return_exceptions=True,
    )
    assert sum(isinstance(r, Run) for r in results) == 1
    assert sum(isinstance(r, NotWaitingError) for r in results) == 1


async def test_a_run_that_is_not_waiting_cannot_be_decided(env: Env) -> None:
    run = waiting_run().model_copy(update={"status": RunStatus.RUNNING})
    await env.saved(run)
    with pytest.raises(NotWaitingError, match="running"):
        await env.service.decide(run.id, Decision.APPROVED, "parth")


async def test_a_failed_change_request_leaves_the_run_waiting_and_can_be_retried() -> None:
    changes = FakeChangeRequests(error=RuntimeError("GitHub is down"))
    env = Env(FixReview(FakeCodebase(), changes))
    run = await env.saved(waiting_run())
    with pytest.raises(ChangeRequestFailedError, match="RuntimeError"):
        await env.service.decide(run.id, Decision.APPROVED, "parth")
    assert (await env.service.get(run.id)).status is RunStatus.WAITING_APPROVAL
    changes.error = None
    done = await env.service.decide(run.id, Decision.APPROVED, "parth")
    assert done.status is RunStatus.SUCCEEDED
    assert len(changes.opened) == 2


async def test_code_that_moved_since_the_test_is_not_approved(changes: FakeChangeRequests) -> None:
    moved = FakeCodebase(workspace(code="def charge(amount):\n    return amount * 2\n"))
    env = Env(FixReview(moved, changes))
    run = await env.saved(waiting_run())
    with pytest.raises(ChangeRequestFailedError, match="code changed since the fix was tested"):
        await env.service.decide(run.id, Decision.APPROVED, "parth")
    assert changes.opened == []


async def test_a_service_with_no_code_any_more_is_not_approved(
    changes: FakeChangeRequests,
) -> None:
    env = Env(FixReview(FakeCodebase(workspace(service="orders")), changes))
    run = await env.saved(waiting_run())
    with pytest.raises(ChangeRequestFailedError, match="no code found"):
        await env.service.decide(run.id, Decision.APPROVED, "parth")


async def test_an_unreadable_proposal_is_not_approved(env: Env) -> None:
    run = waiting_run()
    broken = run.steps["critic-fix"].model_copy(update={"output": {"proposal": {"diff": 1}}})
    run = await env.saved(run.with_step("critic-fix", broken))
    with pytest.raises(ChangeRequestFailedError, match="no readable fix proposal"):
        await env.service.decide(run.id, Decision.APPROVED, "parth")


async def test_without_fixes_configured_a_fix_can_be_rejected_but_not_approved() -> None:
    env = Env(None)
    run = await env.saved(waiting_run())
    with pytest.raises(FixesDisabledError):
        await env.service.decide(run.id, Decision.APPROVED, "parth")
    done = await env.service.decide(run.id, Decision.REJECTED, "parth")
    assert done.status is RunStatus.SUCCEEDED


# ---- the routes ----------------------------------------------------------------------------------


async def client_for(env: Env, token: SecretStr | None = TOKEN) -> httpx.AsyncClient:
    app = create_app(env.service, approval_token=token)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://api")


@pytest.fixture
async def client(env: Env) -> AsyncIterator[httpx.AsyncClient]:
    async with await client_for(env) as c:
        yield c


def problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == PROBLEM_JSON
    body: dict[str, Any] = response.json()
    assert body["type"].endswith(":" + slug)
    return body


async def test_approve_route_returns_the_run_with_its_fix_and_decision(
    env: Env, client: httpx.AsyncClient
) -> None:
    run = await env.saved(waiting_run())
    response = await client.post(
        f"/v1/runs/{run.id}/approve", json={"approver": "parth"}, headers=AUTH
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["fix"]["step_id"] == "critic-fix"
    assert body["fix"]["status"] == "tested"
    assert body["fix"]["proposal"]["files"] == [SERVICE_FILE]
    assert body["fix"]["sandbox"]["passed"] is True
    assert body["fix"]["approval"]["decision"] == "approved"
    assert body["fix"]["approval"]["change_request"]["url"].endswith("/pull/7")


async def test_a_waiting_run_shows_its_fix_before_anyone_decides(
    env: Env, client: httpx.AsyncClient
) -> None:
    run = await env.saved(waiting_run())
    body = (await client.get(f"/v1/runs/{run.id}")).json()
    assert body["status"] == "waiting_approval"
    assert body["fix"]["proposal"]["diff"] == GOOD_DIFF
    assert body["fix"]["approval"] is None


async def test_a_run_without_a_fix_shows_none(env: Env, client: httpx.AsyncClient) -> None:
    run = await env.saved(Run.create(TaskGraph.of(Step(id="logs", action="logs")), created_at=NOW))
    assert (await client.get(f"/v1/runs/{run.id}")).json()["fix"] is None


async def test_reject_route_records_the_rejection(env: Env, client: httpx.AsyncClient) -> None:
    run = await env.saved(waiting_run())
    response = await client.post(
        f"/v1/runs/{run.id}/reject",
        json={"approver": "parth", "comment": "not this way"},
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    approval = response.json()["fix"]["approval"]
    assert approval["decision"] == "rejected"
    assert approval["comment"] == "not this way"


@pytest.mark.parametrize("token", [None, SecretStr("")])
async def test_without_a_token_configured_approvals_are_off(
    env: Env, token: SecretStr | None
) -> None:
    run = await env.saved(waiting_run())
    async with await client_for(env, token=token) as c:
        response = await c.post(f"/v1/runs/{run.id}/approve", json={"approver": "p"}, headers=AUTH)
    problem(response, 503, "approvals-disabled")


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN.get_secret_value()}"}],
)
async def test_a_missing_or_wrong_token_is_refused(
    env: Env, client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    run = await env.saved(waiting_run())
    response = await client.post(
        f"/v1/runs/{run.id}/reject", json={"approver": "p"}, headers=headers
    )
    problem(response, 401, "unauthorized")
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert (await env.service.get(run.id)).status is RunStatus.WAITING_APPROVAL


async def test_an_unknown_run_is_404(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/v1/runs/00000000-0000-0000-0000-000000000000/approve",
        json={"approver": "p"},
        headers=AUTH,
    )
    problem(response, 404, "run-not-found")


async def test_deciding_twice_is_409(env: Env, client: httpx.AsyncClient) -> None:
    run = await env.saved(waiting_run())
    url = f"/v1/runs/{run.id}"
    assert (await client.post(f"{url}/reject", json={"approver": "p"}, headers=AUTH)).is_success
    response = await client.post(f"{url}/approve", json={"approver": "p"}, headers=AUTH)
    problem(response, 409, "not-waiting")


async def test_a_failed_change_request_is_502() -> None:
    env = Env(FixReview(FakeCodebase(), FakeChangeRequests(error=RuntimeError("down"))))
    run = await env.saved(waiting_run())
    async with await client_for(env) as c:
        response = await c.post(f"/v1/runs/{run.id}/approve", json={"approver": "p"}, headers=AUTH)
    problem(response, 502, "change-request-failed")


async def test_approving_without_fixes_configured_is_503() -> None:
    env = Env(None)
    run = await env.saved(waiting_run())
    async with await client_for(env) as c:
        response = await c.post(f"/v1/runs/{run.id}/approve", json={"approver": "p"}, headers=AUTH)
    problem(response, 503, "fixes-disabled")


@pytest.mark.parametrize(
    "body", [{}, {"approver": ""}, {"approver": "x" * 101}, {"approver": "p", "x": 1}]
)
async def test_a_bad_body_is_422(env: Env, client: httpx.AsyncClient, body: dict[str, Any]) -> None:
    run = await env.saved(waiting_run())
    response = await client.post(f"/v1/runs/{run.id}/approve", json=body, headers=AUTH)
    assert response.status_code == 422


async def test_approval_refuses_drift_outside_patch(changes: FakeChangeRequests) -> None:
    env = Env(FixReview(FakeCodebase(workspace(code=BROKEN + "# changed")), changes))
    run = await env.saved(waiting_run())
    with pytest.raises(ChangeRequestFailedError, match="retest"):
        await env.service.decide(run.id, Decision.APPROVED, "tester")
    assert not changes.opened
