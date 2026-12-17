from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.findings import Evidence, Finding
from incidentpilot.domain.fix import Approval, Decision
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.run import (
    InvalidRunTransitionError,
    Run,
    RunStatus,
    StepState,
    StepStatus,
)

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def step(step_id: str, *deps: str) -> Step:
    return Step(id=step_id, action=f"{step_id}_agent", depends_on=frozenset(deps))


@pytest.fixture
def graph() -> TaskGraph:
    return TaskGraph.of(step("plan"), step("metrics", "plan"), step("logs", "plan"))


@pytest.fixture
def run(graph: TaskGraph) -> Run:
    return Run.create(graph, created_at=NOW)


def done(state: StepStatus, *findings: Finding) -> StepState:
    return StepState(status=state, attempts=1, findings=findings)


def finding(step_id: str) -> Finding:
    ev = Evidence(source="loki", query="{service=~'.+'}", summary="errors", observed_at=NOW)
    return Finding(step_id=step_id, claim=f"{step_id} saw errors", confidence=0.5, evidence=(ev,))


def test_new_run_is_pending_with_every_step_pending(run: Run) -> None:
    assert run.status is RunStatus.PENDING
    assert run.usage == Usage()
    assert run.budget == Budget()
    assert set(run.steps) == {"plan", "metrics", "logs"}
    assert all(state == StepState() for state in run.steps.values())
    assert not run.is_terminal


def test_create_keeps_budget_and_incident(graph: TaskGraph) -> None:
    incident = uuid4()
    budget = Budget(max_tokens=1000)
    run = Run.create(graph, created_at=NOW, budget=budget, incident_id=incident)
    assert (run.budget, run.incident_id) == (budget, incident)


def test_create_records_prompts_and_starts_with_no_prompts(graph: TaskGraph) -> None:
    assert Run.create(graph, created_at=NOW).prompts == ()
    run = Run.create(graph, created_at=NOW, prompts=("planner/v1",))
    assert run.prompts == ("planner/v1",)


def test_create_takes_a_chosen_id_or_makes_a_new_one(graph: TaskGraph) -> None:
    chosen = uuid4()
    assert Run.create(graph, created_at=NOW, run_id=chosen).id == chosen
    assert Run.create(graph, created_at=NOW).id != Run.create(graph, created_at=NOW).id


def test_steps_must_match_the_graph(graph: TaskGraph) -> None:
    with pytest.raises(ValidationError, match="one state per graph step"):
        Run(graph=graph, steps={"plan": StepState()}, created_at=NOW)


def test_run_is_immutable(run: Run) -> None:
    with pytest.raises(ValidationError):
        run.status = RunStatus.RUNNING  # type: ignore[misc]


def test_move_to_returns_a_new_run_and_records_the_reason(run: Run) -> None:
    running = run.move_to(RunStatus.RUNNING)
    partial = running.move_to(RunStatus.PARTIAL, reason="tokens budget exhausted")
    assert run.status is RunStatus.PENDING
    assert partial.status is RunStatus.PARTIAL
    assert partial.reason == "tokens budget exhausted"
    assert partial.is_terminal


def test_illegal_move_is_refused(run: Run) -> None:
    with pytest.raises(InvalidRunTransitionError, match="from pending to succeeded"):
        run.move_to(RunStatus.SUCCEEDED)


def test_idempotency_key_is_stable_per_run_and_step(run: Run) -> None:
    assert run.idempotency_key("metrics") == f"{run.id}:metrics"
    assert run.idempotency_key("metrics") == run.idempotency_key("metrics")
    assert run.idempotency_key("metrics") != run.idempotency_key("logs")
    with pytest.raises(KeyError):
        run.idempotency_key("ghost")


def test_with_step_replaces_one_state(run: Run) -> None:
    updated = run.with_step("plan", done(StepStatus.SUCCEEDED))
    assert updated.steps["plan"].status is StepStatus.SUCCEEDED
    assert run.steps["plan"].status is StepStatus.PENDING
    with pytest.raises(KeyError, match="ghost"):
        run.with_step("ghost", StepState())


def test_charge_adds_usage(run: Run) -> None:
    charged = run.charge(Usage(tokens=10, cost_usd=Decimal("0.01"))).charge(Usage(tokens=5))
    assert charged.usage == Usage(tokens=15, cost_usd=Decimal("0.01"))


def test_ready_steps_follow_the_graph(run: Run) -> None:
    assert run.ready_steps() == ("plan",)
    after_plan = run.with_step("plan", done(StepStatus.SUCCEEDED))
    assert after_plan.ready_steps() == ("logs", "metrics")
    logs_running = after_plan.with_step("logs", StepState(status=StepStatus.RUNNING))
    assert logs_running.ready_steps() == ("metrics",)


def test_a_failed_dependency_blocks_its_dependents(run: Run) -> None:
    assert run.with_step("plan", done(StepStatus.FAILED)).ready_steps() == ()


def test_ids_in(run: Run) -> None:
    mixed = run.with_step("plan", done(StepStatus.SUCCEEDED)).with_step(
        "logs", done(StepStatus.FAILED)
    )
    assert mixed.ids_in(StepStatus.SUCCEEDED) == {"plan"}
    assert mixed.ids_in(StepStatus.FAILED, StepStatus.PENDING) == {"logs", "metrics"}


def test_findings_come_in_step_order(run: Run) -> None:
    with_findings = (
        run.with_step("metrics", done(StepStatus.SUCCEEDED, finding("metrics")))
        .with_step("logs", done(StepStatus.SUCCEEDED, finding("logs")))
        .with_step("plan", done(StepStatus.SUCCEEDED))
    )
    assert [f.step_id for f in with_findings.findings()] == ["logs", "metrics"]


def test_outcome(run: Run) -> None:
    every = {s: done(StepStatus.SUCCEEDED) for s in run.steps}
    assert run.model_copy(update={"steps": every}).outcome() is RunStatus.SUCCEEDED
    assert run.outcome() is RunStatus.FAILED
    some = run.with_step("plan", done(StepStatus.SUCCEEDED)).with_step(
        "logs", done(StepStatus.SKIPPED)
    )
    assert some.outcome() is RunStatus.PARTIAL


def test_run_round_trips_through_json_for_checkpoints(run: Run) -> None:
    busy = (
        run.move_to(RunStatus.RUNNING)
        .with_step("plan", done(StepStatus.SUCCEEDED, finding("plan")))
        .charge(Usage(tokens=42, cost_usd=Decimal("0.0003")))
    )
    assert Run.model_validate_json(busy.model_dump_json()) == busy


def test_extend_adds_pending_steps_and_keeps_the_rest(run: Run) -> None:
    started = run.with_step("plan", done(StepStatus.SUCCEEDED))
    bigger = started.extend((step("review", "metrics", "logs"),))
    assert bigger.steps["review"] == StepState()
    assert bigger.steps["plan"].status is StepStatus.SUCCEEDED
    assert "review" in bigger.graph.ids
    assert bigger.extend((step("review", "metrics", "logs"),)) is bigger
    assert started.extend(()) is started


def test_ready_steps_lets_a_join_step_start_after_a_failure(run: Run) -> None:
    review = Step(
        id="review", action="critic", depends_on=frozenset({"metrics", "logs"}), join=True
    )
    r = (
        run.extend((review,))
        .with_step("plan", done(StepStatus.SUCCEEDED))
        .with_step("metrics", done(StepStatus.FAILED))
        .with_step("logs", done(StepStatus.SUCCEEDED))
    )
    assert r.ready_steps() == ("review",)


def test_the_evidence_store_keeps_the_first_observation_of_each_id(run: Run) -> None:
    first = Evidence(id="log:1", source="loki", query="q", summary="first", observed_at=NOW)
    later = first.model_copy(update={"summary": "later"})
    unnamed = Evidence(source="loki", query="q", summary="no id", observed_at=NOW)
    r = run.with_step(
        "plan", StepState(status=StepStatus.SUCCEEDED, attempts=1, evidence=(first, unnamed))
    ).with_step("logs", StepState(status=StepStatus.SUCCEEDED, attempts=1, evidence=(later,)))
    assert r.evidence_store() == {"log:1": first}


def waiting(run: Run, *, metrics: StepStatus = StepStatus.SUCCEEDED) -> Run:
    run = run.move_to(RunStatus.RUNNING)
    run = run.with_step("plan", done(StepStatus.SUCCEEDED))
    run = run.with_step("metrics", done(metrics))
    fix = StepState(status=StepStatus.SUCCEEDED, attempts=1, needs_approval=True)
    return run.with_step("logs", fix).move_to(RunStatus.WAITING_APPROVAL, "fix waits")


def approval(step_id: str = "logs", decision: Decision = Decision.APPROVED) -> Approval:
    return Approval(decision=decision, approver="parth", decided_at=NOW, step_id=step_id)


def test_the_approval_step_is_the_last_succeeded_step_that_asked_for_one(run: Run) -> None:
    assert run.approval_step() is None
    assert waiting(run).approval_step() == "logs"
    failed = StepState(status=StepStatus.FAILED, attempts=1, needs_approval=True)
    assert run.with_step("logs", failed).approval_step() is None


def test_deciding_ends_the_run_with_its_outcome(run: Run) -> None:
    decided = waiting(run).decide(approval())
    assert decided.status is RunStatus.SUCCEEDED
    assert decided.reason is None
    assert decided.approval == approval()
    partial = waiting(run, metrics=StepStatus.FAILED).decide(approval(decision=Decision.REJECTED))
    assert partial.status is RunStatus.PARTIAL
    assert partial.reason == "fix waits"


def test_only_a_waiting_run_can_be_decided_and_only_for_its_fix(run: Run) -> None:
    with pytest.raises(InvalidRunTransitionError):
        run.decide(approval())
    with pytest.raises(InvalidRunTransitionError, match="metrics"):
        waiting(run).decide(approval("metrics"))
    with pytest.raises(InvalidRunTransitionError):
        waiting(run).decide(approval()).decide(approval())
