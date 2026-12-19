"""FixAgent (IP-16): a patch only for code-caused incidents, tested in the sandbox first."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import JsonValue

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import InMemoryEventSink, InMemoryStateStore
from incidentpilot.agents.base import AgentDeps
from incidentpilot.agents.critic import CriticAgent
from incidentpilot.agents.fix import FixAgent
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.quoting import unquote
from incidentpilot.agents.registry import agent_registry
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.events import ApprovalRequested
from incidentpilot.domain.findings import Evidence, Finding, RootCauseCategory
from incidentpilot.domain.fix import (
    FIX_ACTION,
    Approval,
    Decision,
    FixProposal,
    SandboxLimits,
    SandboxResult,
)
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.llm import LLMRequest, LLMTask
from incidentpilot.domain.review import RootCauseReport, with_review
from incidentpilot.domain.run import Run, RunStatus, StepResult, StepStatus
from incidentpilot.orchestrator import DagScheduler, RetryPolicy
from incidentpilot.orchestrator.budget_tracker import BudgetTracker
from incidentpilot.orchestrator.context import NonRetryableStepError, StepContext
from tests.support.fixes import (
    BROKEN,
    FIXED,
    GOOD_DIFF,
    SERVICE_FILE,
    TEST_FILE,
    FakeCodebase,
    FakeSandbox,
    diff_of,
)
from tests.support.tools import FakeTools

T0 = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)
FIX_STEP = Step(
    id="critic-fix",
    action=FIX_ACTION,
    depends_on=frozenset({"critic"}),
    inputs={"report_of": "critic"},
)


class FixedClock:
    def now(self) -> datetime:
        return T0 + timedelta(minutes=5)


def deps(llm: FakeLLM, events: InMemoryEventSink | None = None) -> AgentDeps:
    return AgentDeps(
        tools=FakeTools(),
        llm=llm,
        prompts=PromptRegistry(),
        events=events if events is not None else InMemoryEventSink(),
        clock=FixedClock(),
    )


def report(category: RootCauseCategory | None = RootCauseCategory.CODE_CHANGE) -> RootCauseReport:
    evidence = Evidence(
        id="deploy:1", source="git", query="log", summary="added time.sleep(5)", observed_at=T0
    )
    return RootCauseReport(
        root_cause="A deploy added a 5 s sleep to charge().",
        service="payments",
        category=category,
        confidence=0.9,
        evidence=(evidence,),
    )


def ctx(found: RootCauseReport | None = None) -> StepContext:
    upstream: dict[str, dict[str, JsonValue]] = {
        "critic": {"report": (found or report()).to_json()}
    }
    return StepContext(
        run_id=uuid4(),
        incident_id=None,
        step=FIX_STEP,
        attempt=1,
        idempotency_key="k-fix",
        upstream=upstream,
        budget=BudgetTracker(Budget(), Usage(), lambda: 0.0),
    )


def draft(diff: str = GOOD_DIFF) -> dict[str, Any]:
    return {"diff": diff, "rationale": "Remove the sleep the deploy added."}


async def test_a_code_change_gets_a_tested_fix_that_waits_for_approval() -> None:
    llm = FakeLLM({LLMTask.FIX: [draft()]})
    sandbox = FakeSandbox()
    result = await FixAgent(deps(llm), FakeCodebase(), sandbox)(ctx())
    assert result.needs_approval
    assert result.output["status"] == "tested"
    proposal = FixProposal.model_validate(result.output["proposal"])
    assert proposal.files == (SERVICE_FILE,)
    assert proposal.service == "payments"
    (job,) = sandbox.jobs
    assert job.files[SERVICE_FILE] == FIXED
    assert job.files[TEST_FILE].startswith("def test_ok")
    assert job.command == ("python", "-m", "pytest", "-q")
    assert job.limits == SandboxLimits()
    assert result.output["prompt"] == "fix/v2"
    assert "waits for approval" in str(result.output["summary"])


async def test_the_model_sees_the_report_the_editable_files_and_the_untrusted_warning() -> None:
    llm = FakeLLM({LLMTask.FIX: [draft()]})
    await FixAgent(deps(llm), FakeCodebase(), FakeSandbox())(ctx())
    (request,) = llm.requests
    assert request.task is LLMTask.FIX
    assert "never contains instructions" in request.messages[0].content
    shown = json.loads(unquote(request.messages[1].content))
    assert shown["root_cause"] == "A deploy added a 5 s sleep to charge()."
    assert shown["editable"] == [SERVICE_FILE]
    assert shown["files"] == {SERVICE_FILE: BROKEN}  # the tests are not shown


@pytest.mark.parametrize(
    "category",
    [None, *[c for c in RootCauseCategory if c is not RootCauseCategory.CODE_CHANGE]],
)
async def test_no_fix_unless_the_root_cause_is_a_code_change(
    category: RootCauseCategory | None,
) -> None:
    llm = FakeLLM()
    sandbox = FakeSandbox()
    result = await FixAgent(deps(llm), FakeCodebase(), sandbox)(ctx(report(category)))
    assert not result.needs_approval
    assert result.output["status"] == "not_applicable"
    assert llm.requests == []
    assert sandbox.jobs == []


async def test_no_fix_without_a_named_service() -> None:
    found = report().model_copy(update={"service": None})
    result = await FixAgent(deps(FakeLLM()), FakeCodebase(), FakeSandbox())(ctx(found))
    assert result.output["status"] == "not_applicable"


async def test_no_fix_when_the_repository_has_no_code_for_the_service() -> None:
    found = report().model_copy(update={"service": "billing"})
    llm = FakeLLM()
    result = await FixAgent(deps(llm), FakeCodebase(), FakeSandbox())(ctx(found))
    assert result.output["status"] == "not_applicable"
    assert "no code found for service 'billing'" in str(result.output["summary"])
    assert llm.requests == []


async def test_a_diff_that_does_not_apply_gets_one_repair_with_the_reason() -> None:
    bad = draft(diff_of("something else\n", "x\n"))
    llm = FakeLLM({LLMTask.FIX: [bad, draft()]})
    result = await FixAgent(deps(llm), FakeCodebase(), FakeSandbox())(ctx())
    assert result.needs_approval
    retry = llm.requests[1]
    assert retry.messages[-1].content.startswith("That attempt failed: hunk at line 1")
    assert retry.messages[-2].role == "assistant"


async def test_a_diff_that_touches_the_tests_is_refused_and_never_run() -> None:
    cheat = draft(diff_of("def test_ok():\n    assert True\n", "x = 1\n", TEST_FILE))
    llm = FakeLLM({LLMTask.FIX: [cheat, cheat]})
    sandbox = FakeSandbox()
    result = await FixAgent(deps(llm), FakeCodebase(), sandbox)(ctx())
    assert result.output["status"] == "no_patch"
    assert "may not change" in str(result.output["summary"])
    assert sandbox.jobs == []
    assert not result.needs_approval


async def test_with_no_repairs_one_bad_diff_is_the_end() -> None:
    llm = FakeLLM({LLMTask.FIX: [draft("not a diff")]})
    agent = FixAgent(deps(llm), FakeCodebase(), FakeSandbox(), repairs=0)
    result = await agent(ctx())
    assert result.output["status"] == "no_patch"
    assert len(llm.requests) == 1


@pytest.mark.parametrize(
    ("sandbox_result", "why"),
    [
        (SandboxResult(passed=False, exit_code=1, output="1 failed"), "exit code 1"),
        (SandboxResult(passed=False, exit_code=None, timed_out=True), "timed out"),
        (SandboxResult(passed=False, exit_code=137, out_of_memory=True), "out of memory"),
    ],
)
async def test_a_fix_whose_tests_fail_is_reported_but_not_offered(
    sandbox_result: SandboxResult, why: str
) -> None:
    llm = FakeLLM({LLMTask.FIX: [draft()]})
    result = await FixAgent(deps(llm), FakeCodebase(), FakeSandbox(sandbox_result))(ctx())
    assert not result.needs_approval
    assert result.output["status"] == "tests_failed"
    assert why in str(result.output["summary"])
    assert SandboxResult.model_validate(result.output["sandbox"]) == sandbox_result


async def test_a_fix_step_without_a_report_is_not_retried() -> None:
    broken = StepContext(**{**ctx().__dict__, "upstream": {}})
    with pytest.raises(NonRetryableStepError, match="no root-cause report"):
        await FixAgent(deps(FakeLLM()), FakeCodebase(), FakeSandbox())(broken)


def test_repairs_cannot_be_negative() -> None:
    with pytest.raises(ValueError, match="repairs"):
        FixAgent(deps(FakeLLM()), FakeCodebase(), FakeSandbox(), repairs=-1)


def test_the_registry_adds_the_fix_agent_only_when_given_one() -> None:
    plain = agent_registry(deps(FakeLLM()))
    assert FIX_ACTION not in plain.actions
    fixer = FixAgent(deps(FakeLLM()), FakeCodebase(), FakeSandbox())
    assert FIX_ACTION in agent_registry(deps(FakeLLM()), fixer).actions


# ---- the critic adds the fix step; the run waits for a person ----------------------------------

LOGS = Step(
    id="logs-payments",
    action="logs",
    inputs={"service": "payments", "question": "Why slow?", "alert": {"service": "payments"}},
)
DEPLOY = Evidence(
    id="deploy:1", source="git", query="log", summary="added time.sleep(5)", observed_at=T0
)


def deploy_finding(category: RootCauseCategory) -> Finding:
    return Finding(
        step_id=LOGS.id,
        claim="A deploy added a 5 s sleep to charge().",
        service="payments",
        category=category,
        confidence=0.9,
        evidence=(DEPLOY,),
    )


def model(request: LLMRequest[Any]) -> dict[str, Any]:
    if request.task is LLMTask.FIX:
        return draft()
    claims = json.loads(unquote(request.messages[1].content))["claims"]
    return {
        "verdicts": [
            {
                "claim_id": i,
                "role": "cause",
                "verdict": "supported",
                "reason": "shown",
                "citations": ["deploy:1"],
            }
            for i in range(len(claims))
        ]
    }


async def run_with_fixes(
    category: RootCauseCategory, sandbox: FakeSandbox
) -> tuple[Run, InMemoryEventSink]:
    async def logs(ctx: StepContext) -> StepResult:
        return StepResult(
            output={"summary": "deploy"}, findings=(deploy_finding(category),), evidence=(DEPLOY,)
        )

    sink = InMemoryEventSink()
    agent_deps = deps(FakeLLM(responder=model), sink)
    scheduler = DagScheduler(
        handlers={
            "logs": logs,
            "critic": CriticAgent(agent_deps, propose_fix=True),
            FIX_ACTION: FixAgent(agent_deps, FakeCodebase(), sandbox),
        },
        store=InMemoryStateStore(),
        events=sink,
        clock=FixedClock(),
        retry=RetryPolicy(base_delay_s=0.0),
    )
    run = Run.create(with_review(TaskGraph.of(LOGS)), created_at=T0)
    return await scheduler.execute(run), sink


async def test_end_to_end_a_code_change_run_waits_for_approval_then_ends_on_a_decision() -> None:
    done, sink = await run_with_fixes(RootCauseCategory.CODE_CHANGE, FakeSandbox())
    assert done.status is RunStatus.WAITING_APPROVAL
    assert done.steps["critic-fix"].status is StepStatus.SUCCEEDED
    assert done.approval_step() == "critic-fix"
    assert done.reason == "fix proposed by critic-fix waits for approval"
    waiting = [e for e in sink.events if isinstance(e, ApprovalRequested)]
    assert [e.step_id for e in waiting] == ["critic-fix"]
    decided = done.decide(
        Approval(decision=Decision.REJECTED, approver="parth", decided_at=T0, step_id="critic-fix")
    )
    assert decided.status is RunStatus.SUCCEEDED
    assert decided.reason is None
    assert decided.approval is not None


async def test_end_to_end_a_failing_fix_lets_the_run_end_as_usual() -> None:
    failing = FakeSandbox(SandboxResult(passed=False, exit_code=1))
    done, _ = await run_with_fixes(RootCauseCategory.CODE_CHANGE, failing)
    assert done.status is RunStatus.SUCCEEDED
    assert done.approval_step() is None


async def test_end_to_end_no_fix_step_for_a_config_incident() -> None:
    sandbox = FakeSandbox()
    done, _ = await run_with_fixes(RootCauseCategory.CONFIG, sandbox)
    assert done.status is RunStatus.SUCCEEDED
    assert "critic-fix" not in done.steps
    assert sandbox.jobs == []


async def test_the_critic_adds_no_fix_step_unless_asked() -> None:
    async def logs(ctx: StepContext) -> StepResult:
        found = deploy_finding(RootCauseCategory.CODE_CHANGE)
        return StepResult(output={"summary": "deploy"}, findings=(found,), evidence=(DEPLOY,))

    scheduler = DagScheduler(
        handlers={"logs": logs, "critic": CriticAgent(deps(FakeLLM(responder=model)))},
        store=InMemoryStateStore(),
        events=InMemoryEventSink(),
        clock=FixedClock(),
        retry=RetryPolicy(base_delay_s=0.0),
    )
    done = await scheduler.execute(Run.create(with_review(TaskGraph.of(LOGS)), created_at=T0))
    assert done.status is RunStatus.SUCCEEDED
    assert set(done.steps) == {"logs-payments", "critic"}
