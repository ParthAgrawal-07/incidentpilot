"""The eval runner and its two diagnosers, against fakes (no stack, no model, no network)."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from benchmark.bench import (
    Bench,
    Journal,
    main,
    read_subset,
    render_markdown,
    select,
    write_results,
)
from benchmark.catalog import Catalog, Scenario, load_benchmark
from benchmark.compare import nightly_errors
from benchmark.diagnosers import (
    LANGGRAPH,
    MULTI_AGENT,
    SINGLE_AGENT,
    ApiDiagnoser,
    BaselineDiagnoser,
    LangGraphDiagnoser,
    NoAlertError,
    alert_of,
    by_name,
    from_report,
)
from benchmark.runner import ScenarioResult
from benchmark.scoring import Diagnosis
from incidentpilot.agents.single_agent import BaselineResult, Hypothesis
from incidentpilot.api.schemas import Report
from incidentpilot.domain.budget import Usage
from incidentpilot.domain.findings import Evidence, Finding, RootCauseCategory
from incidentpilot.domain.llm import TokenUsage
from incidentpilot.domain.models import Alert
from incidentpilot.domain.review import EvidenceQuality
from incidentpilot.domain.run import RunStatus

T0 = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return load_benchmark()


def alerted(scenario: Scenario, status: str = "alerted") -> ScenarioResult:
    labels = {
        "alertname": scenario.expected_alert.alertname,
        "service": scenario.expected_alert.service,
        "severity": "critical",
    }
    alert = {
        "status": "firing",
        "labels": labels,
        "annotations": {"summary": "it broke"},
        "startsAt": T0.isoformat(),
    }
    return ScenarioResult(
        scenario_id=scenario.id,
        status=status,  # type: ignore[arg-type]
        started_at=T0,
        injected_at=T0,
        seconds_to_alert=30.0 if status == "alerted" else None,
        expected_alert=scenario.expected_alert,
        alert=alert if status == "alerted" else None,
        webhook_payload=None,
        injection=list(scenario.injection),
        ground_truth=scenario.root_cause,
    )


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


# ---- alert conversion -------------------------------------------------------------------------


def test_alert_of_turns_the_recorded_alert_into_a_domain_alert(catalog: Catalog) -> None:
    alert = alert_of(alerted(catalog.get("payments-error-rate")))
    assert (alert.name, alert.service, alert.summary) == ("HighErrorRate", "payments", "it broke")
    assert alert.starts_at == T0


def test_alert_of_rejects_results_without_a_usable_alert(catalog: Catalog) -> None:
    scenario = catalog.get("payments-error-rate")
    with pytest.raises(NoAlertError, match="no alert"):
        alert_of(alerted(scenario, status="timeout"))
    broken = alerted(scenario).model_copy(
        update={"alert": {"status": "firing", "labels": {}, "startsAt": T0.isoformat()}}
    )
    with pytest.raises(NoAlertError, match="alertname"):
        alert_of(broken)


# ---- IncidentPilot through its API -------------------------------------------------------------


def report(run_id: uuid.UUID, status: RunStatus, complete: bool) -> dict[str, Any]:
    evidence = (Evidence(id="log:1", source="loki", query="q", summary="x", observed_at=T0),)
    finding = Finding(
        step_id="logs-payments",
        claim="Payments returns 500s.",
        service="payments",
        category=RootCauseCategory.APPLICATION,
        confidence=0.9,
        evidence=evidence,
    )
    body = Report(
        run_id=run_id,
        status=status,
        complete=complete,
        findings=[finding] if complete else [],
        steps=[],
        usage=Usage(tokens=1234, cost_usd=Decimal("0.0021"), steps=3),
        prompts=[],
        evidence_quality=EvidenceQuality(cited=4, supported=3, reviewed=True),
    )
    return body.model_dump(mode="json")


@dataclass
class FakeApi:
    final: RunStatus = RunStatus.SUCCEEDED
    polls_until_done: int = 2
    run_id: uuid.UUID = field(default_factory=uuid.uuid4)
    posted: list[dict[str, Any]] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    polls: int = 0
    fail_post: bool = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/runs":
            if self.fail_post:
                return httpx.Response(503, json={"detail": "down"})
            self.posted.append(json.loads(request.content))
            self.keys.append(request.headers["Idempotency-Key"])
            return httpx.Response(201, json={"id": str(self.run_id)})
        if request.url.path == f"/v1/runs/{self.run_id}/report":
            self.polls += 1
            done = self.polls >= self.polls_until_done
            status = self.final if done else RunStatus.RUNNING
            return httpx.Response(200, json=report(self.run_id, status, done))
        return httpx.Response(404)


def api_diagnoser(api: FakeApi, clock: Clock, timeout_s: float = 600) -> ApiDiagnoser:
    client = httpx.Client(transport=httpx.MockTransport(api.handle), base_url="http://api")
    return ApiDiagnoser(
        base_url="http://api",
        client=client,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        timeout_s=timeout_s,
        poll_s=5,
    )


def test_api_diagnoser_starts_a_run_and_reads_its_report(catalog: Catalog) -> None:
    api, clock = FakeApi(), Clock()
    result = alerted(catalog.get("payments-error-rate"))

    first = api_diagnoser(api, clock).diagnose(result, 1)
    second = api_diagnoser(api, clock).diagnose(result, 2)

    assert first.system == MULTI_AGENT
    assert first.status == "ok"
    assert [(c.service, c.category) for c in first.candidates] == [("payments", "application")]
    assert (first.cited_evidence, first.supported_evidence) == (4, 3)
    assert (first.tokens, first.cost_usd) == (1234, Decimal("0.0021"))
    assert first.run_id == str(api.run_id)
    assert first.seconds == 5.0  # one poll interval
    assert api.posted[0]["alert"]["service"] == "payments"
    assert len(set(api.keys)) == 2  # every repeat is a new run
    assert second.repeat == 2


def test_a_run_waiting_for_fix_approval_counts_as_diagnosed(catalog: Catalog) -> None:
    api = FakeApi(final=RunStatus.WAITING_APPROVAL)
    out = api_diagnoser(api, Clock()).diagnose(alerted(catalog.get("payments-error-rate")), 1)
    assert out.status == "ok"


def test_a_failed_run_is_scored_as_failed(catalog: Catalog) -> None:
    api = FakeApi(final=RunStatus.FAILED)
    out = api_diagnoser(api, Clock()).diagnose(alerted(catalog.get("payments-error-rate")), 1)
    assert out.status == "failed"


def test_a_run_that_never_finishes_times_out(catalog: Catalog) -> None:
    api = FakeApi(polls_until_done=10_000)
    out = api_diagnoser(api, Clock(), timeout_s=20).diagnose(
        alerted(catalog.get("payments-error-rate")), 1
    )
    assert out.status == "timeout"
    assert out.error is not None
    assert str(api.run_id) in out.error


def test_an_api_error_is_recorded_not_raised(catalog: Catalog) -> None:
    api = FakeApi(fail_post=True)
    out = api_diagnoser(api, Clock()).diagnose(alerted(catalog.get("payments-error-rate")), 1)
    assert out.status == "error"
    assert out.error is not None
    assert "503" in out.error


# ---- the single-agent baseline -----------------------------------------------------------------


def baseline_result(error: str | None = None) -> BaselineResult:
    evidence = {"log:1": Evidence(id="log:1", source="t", query="q", summary="x", observed_at=T0)}
    return BaselineResult(
        hypotheses=(
            Hypothesis(
                claim="payments is broken",
                service="payments",
                category=RootCauseCategory.APPLICATION,
                citations=["log:1"],
            ),
        ),
        cited=frozenset({"log:1", "made:up"}),
        evidence=evidence,
        usage=TokenUsage(prompt_tokens=700, completion_tokens=300),
        cost_usd=Decimal("0.001"),
        turns=2,
        tool_calls=3,
        prompt="single_agent/v1",
        error=error,
    )


def test_baseline_diagnoser_scores_the_baseline_result(catalog: Catalog) -> None:
    seen: list[Alert] = []

    async def investigate(alert: Alert) -> BaselineResult:
        seen.append(alert)
        return baseline_result()

    out = BaselineDiagnoser(investigate=investigate).diagnose(
        alerted(catalog.get("payments-error-rate")), 3
    )

    assert seen[0].service == "payments"
    assert out.system == SINGLE_AGENT
    assert out.status == "ok"
    assert out.repeat == 3
    assert [(c.service, c.category) for c in out.candidates] == [("payments", "application")]
    assert (out.cited_evidence, out.supported_evidence) == (2, 1)
    assert (out.tokens, out.cost_usd) == (1000, Decimal("0.001"))


def test_baseline_errors_are_recorded(catalog: Catalog) -> None:
    async def failing(_alert: Alert) -> BaselineResult:
        return baseline_result(error="rate limited")

    async def crashing(_alert: Alert) -> BaselineResult:
        raise RuntimeError("mcp server died")

    result = alerted(catalog.get("payments-error-rate"))
    assert BaselineDiagnoser(investigate=failing).diagnose(result, 1).status == "failed"
    crashed = BaselineDiagnoser(investigate=crashing).diagnose(result, 1)
    assert crashed.status == "error"
    assert crashed.error is not None
    assert "mcp server died" in crashed.error


def test_by_name_builds_the_named_systems_in_order() -> None:
    systems = by_name([SINGLE_AGENT, MULTI_AGENT, LANGGRAPH], "http://x:1")
    assert [s.name for s in systems] == [SINGLE_AGENT, MULTI_AGENT, LANGGRAPH]
    assert systems[1].base_url == "http://x:1"
    with pytest.raises(ValueError, match="unknown system"):
        by_name(["three-agents"], "http://x")


# ---- the same agents orchestrated by LangGraph (IP-23) ------------------------------------------


def test_langgraph_diagnoser_scores_the_report_like_the_api(catalog: Catalog) -> None:
    seen: list[Alert] = []
    run_id = uuid.uuid4()
    clock = Clock()

    async def investigate(alert: Alert) -> Report:
        seen.append(alert)
        clock.sleep(7)
        return Report.model_validate(report(run_id, RunStatus.SUCCEEDED, complete=True))

    result = alerted(catalog.get("payments-error-rate"))
    out = LangGraphDiagnoser(investigate=investigate, monotonic=clock.monotonic).diagnose(result, 2)
    api = api_diagnoser(FakeApi(run_id=run_id), Clock()).diagnose(result, 2)

    assert seen[0].service == "payments"
    assert out.system == LANGGRAPH
    assert out.seconds == 7.0
    same = ("status", "candidates", "cited_evidence", "supported_evidence", "tokens", "cost_usd")
    assert [getattr(out, f) for f in same] == [getattr(api, f) for f in same]
    assert out.run_id == str(run_id)


def test_langgraph_failures_are_recorded(catalog: Catalog) -> None:
    async def partial_failure(_alert: Alert) -> Report:
        return Report.model_validate(report(uuid.uuid4(), RunStatus.FAILED, complete=True))

    async def crashing(_alert: Alert) -> Report:
        raise RuntimeError("GROQ_API_KEY is not set")

    result = alerted(catalog.get("payments-error-rate"))
    assert LangGraphDiagnoser(investigate=partial_failure).diagnose(result, 1).status == "failed"
    crashed = LangGraphDiagnoser(investigate=crashing).diagnose(result, 1)
    assert crashed.status == "error"
    assert crashed.error is not None
    assert "GROQ_API_KEY" in crashed.error


# ---- the eval runner ---------------------------------------------------------------------------


@dataclass
class Scripted:
    """A diagnoser that names the right root cause for some scenarios and records its calls."""

    name: str
    right_for: set[str]
    calls: list[tuple[str, int]] = field(default_factory=list)

    def diagnose(self, scenario: ScenarioResult, repeat: int) -> Diagnosis:
        self.calls.append((scenario.scenario_id, repeat))
        truth = scenario.ground_truth
        right = scenario.scenario_id in self.right_for
        service = truth.service if right else "gateway"
        return Diagnosis.model_validate(
            {
                "system": self.name,
                "scenario_id": scenario.scenario_id,
                "repeat": repeat,
                "status": "ok",
                "candidates": [{"service": service, "category": truth.category.value}],
                "seconds": 10.0 * repeat,
            }
        )


@dataclass
class FakeRunner:
    catalog: Catalog
    never_alerts: set[str] = field(default_factory=set)
    injected: list[str] = field(default_factory=list)

    def __call__(self, scenario: Scenario, during: Any) -> ScenarioResult:
        self.injected.append(scenario.id)
        if scenario.id in self.never_alerts:
            return alerted(scenario, status="timeout")
        result = alerted(scenario)
        during(result)
        return result


IDS = ["payments-error-rate", "inventory-slow-query", "orders-memory-leak"]


def scenarios(catalog: Catalog) -> list[Scenario]:
    return [catalog.get(i) for i in IDS]


def test_bench_diagnoses_every_alert_with_every_system_and_repeat(
    catalog: Catalog, tmp_path: Path
) -> None:
    multi = Scripted(MULTI_AGENT, right_for=set(IDS))
    single = Scripted(SINGLE_AGENT, right_for={"payments-error-rate"})
    runner = FakeRunner(catalog, never_alerts={"orders-memory-leak"})
    bench = Bench(
        run_scenario=runner,
        diagnosers=[multi, single],
        journal=Journal(tmp_path / "run.jsonl"),
        repeats=3,
        parallel=2,
        log=lambda _m: None,
    )

    runs = bench.run(scenarios(catalog))

    assert runner.injected == IDS
    assert sorted(multi.calls) == sorted((i, r) for i in IDS[:2] for r in (1, 2, 3))
    assert [s.system for s in runs.summaries] == [MULTI_AGENT, SINGLE_AGENT]
    assert runs.summaries[0].top1_accuracy.mean == 1.0
    assert runs.summaries[1].top1_accuracy.mean == 0.5
    assert runs.summaries[0].median_s.mean == pytest.approx(20.0)
    assert [o.scenario_id for o in runs.not_alerted] == ["orders-memory-leak"]
    assert len(runs.scores) == 12


def test_a_stopped_run_resumes_without_injecting_finished_scenarios_again(
    catalog: Catalog, tmp_path: Path
) -> None:
    path = tmp_path / "run.jsonl"
    first = Scripted(MULTI_AGENT, right_for=set(IDS))
    Bench(
        run_scenario=FakeRunner(catalog),
        diagnosers=[first],
        journal=Journal(path),
        repeats=2,
        log=lambda _m: None,
    ).run(scenarios(catalog)[:1])

    again = Scripted(MULTI_AGENT, right_for=set(IDS))
    runner = FakeRunner(catalog)
    runs = Bench(
        run_scenario=runner,
        diagnosers=[again],
        journal=Journal(path),
        repeats=2,
        log=lambda _m: None,
    ).run(scenarios(catalog))

    assert runner.injected == IDS[1:]
    assert ("payments-error-rate", 1) not in again.calls
    assert len(runs.scores) == 6


def test_more_repeats_later_only_runs_the_missing_ones(catalog: Catalog, tmp_path: Path) -> None:
    path = tmp_path / "run.jsonl"
    one = scenarios(catalog)[:1]
    Bench(FakeRunner(catalog), [Scripted(MULTI_AGENT, set())], Journal(path), repeats=1).run(one)

    later = Scripted(MULTI_AGENT, set())
    Bench(FakeRunner(catalog), [later], Journal(path), repeats=3, log=lambda _m: None).run(one)

    assert later.calls == [("payments-error-rate", 2), ("payments-error-rate", 3)]


def test_results_are_written_as_json_and_markdown(catalog: Catalog, tmp_path: Path) -> None:
    bench = Bench(
        run_scenario=FakeRunner(catalog, never_alerts={"orders-memory-leak"}),
        diagnosers=[Scripted(MULTI_AGENT, set(IDS)), Scripted(SINGLE_AGENT, set())],
        journal=Journal(tmp_path / "x.jsonl"),
        repeats=1,
        log=lambda _m: None,
    )
    runs = bench.run(scenarios(catalog))

    json_path, md_path = write_results(
        "2026-12-17", tmp_path / "out", runs, {"scenarios": 3, "repeats": 1}
    )

    data = json.loads(json_path.read_text())
    assert data["name"] == "2026-12-17"
    assert [s["system"] for s in data["summaries"]] == [MULTI_AGENT, SINGLE_AGENT]
    assert data["settings"]["repeats"] == 1
    text = md_path.read_text()
    assert text.startswith("# Benchmark 2026-12-17")
    assert "| Top-1 root-cause accuracy (%) | 100.0 | 0.0 |" in text
    assert "2 of 3 scenarios diagnosed." in text
    assert "- orders-memory-leak: timeout" in text
    assert render_markdown("n", runs, 3) == text.replace("2026-12-17", "n")


def test_journal_ignores_blank_lines_and_unknown_records(tmp_path: Path) -> None:
    path = tmp_path / "j.jsonl"
    path.write_text('\n{"kind": "note", "text": "hi"}\n', encoding="utf-8")
    journal = Journal(path)
    assert journal.outcomes == {}
    assert journal.diagnoses == {}


def test_select_by_id_and_limit(catalog: Catalog) -> None:
    all_ = catalog.scenarios
    assert [s.id for s in select(all_, "inventory-slow-query, payments-error-rate", None)] == [
        "inventory-slow-query",
        "payments-error-rate",
    ]
    assert len(select(all_, None, 15)) == 15
    assert len(select(all_, None, None)) == len(all_)
    with pytest.raises(KeyError, match="nope"):
        select(all_, "nope", None)


def test_cli_lists_scenarios(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--list", "--limit", "2"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2
    assert out[0].startswith("payments-bad-commit-fee-fraction")


def test_cli_rejects_unknown_scenarios_and_systems(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--only", "nope"]) == 2
    assert main(["--systems", "three-agents"]) == 2
    err = capsys.readouterr().err
    assert "nope" in err
    assert "unknown system" in err


def test_the_nightly_subset_has_fifteen_known_scenarios_covering_every_category(
    catalog: Catalog,
) -> None:
    chosen = select(catalog.scenarios, read_subset("nightly"), None)
    assert len(chosen) == 15
    assert {s.root_cause.category for s in chosen} == {
        s.root_cause.category for s in catalog.scenarios
    }
    assert {s.root_cause.service for s in chosen} == {"gateway", "orders", "payments", "inventory"}


def test_a_subset_can_be_a_file(tmp_path: Path, catalog: Catalog) -> None:
    path = tmp_path / "mine.txt"
    path.write_text("# comment\npayments-down\n\norders-memory-leak\n", encoding="utf-8")
    assert read_subset(str(path)) == "payments-down,orders-memory-leak"


def test_cli_lists_a_subset_and_rejects_a_missing_one(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--list", "--subset", "nightly"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 15
    assert main(["--list", "--subset", "no-such-subset"]) == 2
    assert "no-such-subset" in capsys.readouterr().err


def test_resume_orphaned_diagnosis_and_filter_subset(catalog: Catalog, tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    system = Scripted(MULTI_AGENT, set(IDS))
    bench = Bench(FakeRunner(catalog), [system], Journal(path), repeats=1)
    selected = scenarios(catalog)
    bench.run(selected[1:])
    d = system.diagnose(alerted(selected[0]), 1)
    bench.journal.record(d.model_copy(update={"status": "failed"}))
    bench.journal = Journal(path)
    runs = bench.run(selected[:1])
    assert len(runs.scores) == 1
    assert not runs.scores[0].top1
    assert not runs.scores[0].top3


def test_nightly_checks_service_accuracy_and_coverage(catalog: Catalog, tmp_path: Path) -> None:
    chosen = select(catalog.scenarios, read_subset("nightly"), None)
    ids = {s.id for s in chosen}
    controls = by_name(["alert-only"], "unused")
    bench = Bench(
        FakeRunner(catalog),
        [Scripted(MULTI_AGENT, ids), Scripted(SINGLE_AGENT, ids), *controls],
        Journal(tmp_path / "night.jsonl"),
        repeats=1,
    )
    data = bench.run(chosen).model_dump(mode="json")
    data["settings"] = {"scenario_ids": sorted(ids), "repeats": 1}
    assert not nightly_errors(data)
    control = next(item for item in data["cascades"] if item["system"] == "alert-only")
    assert control["service_top3_accuracy"]["mean"] == 0
    data["summaries"][0]["service_top1_accuracy"]["mean"] = 0.5
    assert len(nightly_errors(data)) == 1
    data["scores"] = []
    assert len(nightly_errors(data)) == 3


def test_reviewed_abstention_cannot_score_a_disputed_candidate(catalog: Catalog) -> None:
    raw = report(uuid.uuid4(), RunStatus.SUCCEEDED, True)
    raw["reviewed"] = True
    raw["findings"][0].update(role="cause", contradicted_by=["log:1"])
    scenario = alerted(catalog.get("payments-error-rate"))
    result = from_report(MULTI_AGENT, scenario, 1, Report.model_validate(raw), 1)
    assert result.candidates == []
