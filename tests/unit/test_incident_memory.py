"""Incident memory (IP-18): what a resolved run leaves behind, and finding similar ones."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from incidentpilot.adapters.incident_memory import (
    INCIDENT,
    RetrievalIncidentMemory,
    incident_document,
    incident_from_document,
)
from incidentpilot.domain.findings import RootCauseCategory
from incidentpilot.domain.fix import Approval, Decision
from incidentpilot.domain.memory import RESOLVED, PastIncident, alert_query, past_incident
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.review import RootCauseReport
from incidentpilot.domain.run import Run, RunStatus, StepResult, StepState, StepStatus
from incidentpilot.orchestrator import StepContext
from incidentpilot.retrieval import (
    Document,
    HashingEmbedder,
    HybridRetriever,
    InMemoryIndex,
    LexicalReranker,
)
from tests.support.orchestration import Recorder, new_run, step
from tests.unit.test_worker import make

ALERT = Alert(
    name="MemoryGrowth",
    service="orders",
    severity=Severity.WARNING,
    summary="orders memory keeps growing",
    starts_at=datetime(2026, 12, 1, tzinfo=UTC),
)
REPORT = RootCauseReport(
    root_cause="the order cache is never evicted",
    service="orders",
    category=RootCauseCategory.APPLICATION,
    confidence=0.8,
)


def resolved(report: RootCauseReport = REPORT, status: RunStatus = RunStatus.SUCCEEDED) -> Run:
    run = new_run(
        step("plan", inputs={"alert": ALERT.model_dump(mode="json")}),
        step("report", "plan"),
    )
    state = StepState(status=StepStatus.SUCCEEDED, output={"report": report.to_json()})
    run = run.with_step("report", state)
    return run.model_copy(update={"status": status})


# ---------- domain ----------


def test_a_resolved_run_with_a_root_cause_becomes_a_past_incident() -> None:
    run = resolved()
    incident = past_incident(run)
    assert incident == PastIncident(
        id=f"incident:{run.id}",
        alert="MemoryGrowth",
        service="orders",
        summary="orders memory keeps growing",
        root_cause="the order cache is never evicted",
        category="application",
    )
    assert incident.search_text().endswith("Root cause: the order cache is never evicted")


def decided(decision: Decision) -> Run:
    approval = Approval(
        decision=decision, approver="parth", decided_at=ALERT.starts_at, step_id="report"
    )
    return resolved().model_copy(update={"approval": approval})


def test_an_unreviewed_run_is_remembered_as_critic_verified() -> None:
    incident = past_incident(resolved())
    assert incident is not None
    assert incident.provenance == "critic"


def test_an_approved_fix_makes_the_incident_human_confirmed() -> None:
    incident = past_incident(decided(Decision.APPROVED))
    assert incident is not None
    assert incident.provenance == "human"


def test_a_rejected_fix_confirms_nothing() -> None:
    incident = past_incident(decided(Decision.REJECTED))
    assert incident is not None
    assert incident.provenance == "critic"


def test_partial_runs_count_and_the_alert_service_fills_in() -> None:
    report = REPORT.model_copy(update={"service": None, "category": None})
    incident = past_incident(resolved(report, RunStatus.PARTIAL))
    assert incident is not None
    assert (incident.service, incident.category) == ("orders", None)
    assert RunStatus.PARTIAL in RESOLVED


@pytest.mark.parametrize(
    "status", [RunStatus.FAILED, RunStatus.WAITING_APPROVAL, RunStatus.RUNNING]
)
def test_unresolved_runs_are_not_remembered(status: RunStatus) -> None:
    assert past_incident(resolved(status=status)) is None


def test_runs_without_a_root_cause_alert_or_report_are_not_remembered() -> None:
    assert past_incident(resolved(REPORT.model_copy(update={"root_cause": None}))) is None
    bare = new_run(step("a")).model_copy(update={"status": RunStatus.SUCCEEDED})
    assert past_incident(bare) is None
    no_alert = new_run(step("a")).with_step(
        "a", StepState(status=StepStatus.SUCCEEDED, output={"report": REPORT.to_json()})
    )
    assert past_incident(no_alert.model_copy(update={"status": RunStatus.SUCCEEDED})) is None


def test_malformed_alerts_and_reports_are_ignored() -> None:
    bad_alert = new_run(step("a", inputs={"alert": {"name": "x"}})).with_step(
        "a", StepState(status=StepStatus.SUCCEEDED, output={"report": REPORT.to_json()})
    )
    assert past_incident(bad_alert.model_copy(update={"status": RunStatus.SUCCEEDED})) is None
    run = resolved().with_step(
        "report", StepState(status=StepStatus.SUCCEEDED, output={"report": {"oops": 1}})
    )
    assert past_incident(run) is None


def test_alert_query_names_the_alert_service_and_summary() -> None:
    assert alert_query(ALERT) == "MemoryGrowth on orders. orders memory keeps growing"
    assert alert_query(ALERT.model_copy(update={"summary": ""})) == "MemoryGrowth on orders."


def test_past_incidents_need_their_core_fields() -> None:
    with pytest.raises(ValidationError):
        PastIncident(id="x", alert="a", service="s", root_cause="")


# ---------- adapter ----------

INCIDENTS = [
    PastIncident(
        id="inc-memory",
        alert="MemoryGrowth",
        service="orders",
        summary="orders memory grew until the pods were killed",
        root_cause="the order cache is never evicted",
        category="application",
    ),
    PastIncident(
        id="inc-config",
        alert="HighErrorRate",
        service="payments",
        summary="payments returned 500s after a deploy",
        root_cause="a bad fee configuration value",
    ),
]


def memory(min_score: float = 0.25) -> RetrievalIncidentMemory:
    retriever = HybridRetriever(InMemoryIndex(), HashingEmbedder(), LexicalReranker())
    return RetrievalIncidentMemory(retriever, min_score=min_score)


def test_documents_round_trip_with_their_score() -> None:
    for incident in INCIDENTS:
        document = incident_document(incident)
        assert document.kind == INCIDENT
        assert document.title == f"{incident.alert} on {incident.service}"
        back = incident_from_document(document, 0.12345)
        assert back == incident.model_copy(update={"score": 0.123})
    assert "category" not in incident_document(INCIDENTS[1]).metadata


async def test_similar_finds_the_matching_incident_first(caplog: pytest.LogCaptureFixture) -> None:
    store = memory()
    with caplog.at_level(logging.INFO, logger="incidentpilot.adapters.incident_memory"):
        for incident in INCIDENTS:
            await store.remember(incident)
    assert "incident memory: remembered inc-memory" in caplog.text
    found = await store.similar(ALERT, 3)
    assert found[0].id == "inc-memory"
    assert 0.25 <= found[0].score <= 1.0


async def test_unrelated_alerts_get_nothing_and_runbooks_are_not_incidents() -> None:
    store = memory()
    await store.remember(INCIDENTS[0])
    await store.retriever.add(
        [Document("runbook:memory", "runbook", "Memory keeps growing", "orders memory growing")]
    )
    unrelated = ALERT.model_copy(
        update={"name": "DiskFull", "service": "ledger", "summary": "volume at 99%"}
    )
    assert await store.similar(unrelated, 3) == []
    assert [p.id for p in await store.similar(ALERT, 5)] == ["inc-memory"]
    assert await memory(min_score=1.01).similar(ALERT, 3) == []


async def test_incident_documents_missing_fields_are_skipped() -> None:
    store = memory(min_score=0.0)
    await store.retriever.add(
        [Document("inc-odd", INCIDENT, "MemoryGrowth on orders", "orders memory growing")]
    )
    assert await store.similar(ALERT, 3) == []


# ---------- worker ----------


class Reporter(Recorder):
    """Each step returns the report; the run therefore ends with a root cause."""

    async def __call__(self, ctx: StepContext) -> StepResult:
        await super().__call__(ctx)
        return StepResult(output={"report": REPORT.to_json()})


class SpyMemory:
    def __init__(self, error: Exception | None = None) -> None:
        self.remembered: list[PastIncident] = []
        self.error = error

    async def remember(self, incident: PastIncident) -> None:
        if self.error is not None:
            raise self.error
        self.remembered.append(incident)

    async def similar(self, alert: Alert, limit: int) -> list[PastIncident]:
        return []


def alert_run() -> Run:
    return new_run(step("a", inputs={"alert": ALERT.model_dump(mode="json")}))


async def test_the_worker_remembers_a_resolved_run() -> None:
    spy = SpyMemory()
    worker, *_ = make(Reporter(), memory=spy)
    run = alert_run()
    await worker.submit(run)
    finished = await worker.run_once()
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert [p.id for p in spy.remembered] == [f"incident:{run.id}"]


async def test_the_worker_skips_runs_without_a_root_cause() -> None:
    spy = SpyMemory()
    worker, *_ = make(memory=spy)
    await worker.submit(alert_run())
    assert await worker.run_once() is not None
    assert spy.remembered == []


async def test_a_memory_failure_is_logged_and_the_run_still_finishes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    worker, _, store, _ = make(Reporter(), memory=SpyMemory(RuntimeError("index down")))
    run = alert_run()
    await worker.submit(run)
    with caplog.at_level(logging.WARNING, logger="incidentpilot.worker"):
        finished = await worker.run_once()
    assert finished is not None
    assert store.runs[run.id].status is RunStatus.SUCCEEDED
    assert f"could not remember run {run.id} in incident memory" in caplog.messages


async def test_prefer_confirmed_incident_over_identical_model_hint() -> None:
    index = memory()
    unconfirmed = INCIDENTS[0]
    confirmed = unconfirmed.model_copy(update={"id": "confirmed", "provenance": "resolution"})
    await index.remember(unconfirmed)
    await index.remember(confirmed)
    assert (await index.similar(ALERT, 2))[0].id == "confirmed"
