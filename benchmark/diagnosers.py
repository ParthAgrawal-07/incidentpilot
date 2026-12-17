"""The systems the benchmark scores: IncidentPilot through its API, and the single-agent baseline.

Both take the alert a scenario fired (as Alertmanager sent it) and return a ``Diagnosis``:
ranked root-cause candidates, the evidence counts behind evidence precision, time, tokens and
cost. The eval runner treats them the same way.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from benchmark.runner import ScenarioResult
from benchmark.scoring import Candidate, Diagnosis, DiagnosisStatus
from incidentpilot.agents.single_agent import BaselineResult
from incidentpilot.api.schemas import AlertmanagerAlert, Report
from incidentpilot.api.service import to_alert
from incidentpilot.domain.models import Alert
from incidentpilot.domain.run import RunStatus

MULTI_AGENT = "multi-agent"
SINGLE_AGENT = "single-agent"


class Diagnoser(Protocol):
    """One system under test."""

    name: str

    def diagnose(self, scenario: ScenarioResult, repeat: int) -> Diagnosis: ...


class NoAlertError(ValueError):
    """The scenario result has no usable alert to diagnose."""


def alert_of(result: ScenarioResult) -> Alert:
    """The domain Alert for the alert a scenario fired."""
    if result.alert is None:
        raise NoAlertError(f"{result.scenario_id}: no alert was recorded")
    alert = to_alert(AlertmanagerAlert.model_validate(result.alert))
    if alert is None:
        raise NoAlertError(f"{result.scenario_id}: the alert has no alertname or service")
    return alert


def _failed(
    system: str, result: ScenarioResult, repeat: int, status: DiagnosisStatus, error: str, s: float
) -> Diagnosis:
    return Diagnosis(
        system=system,
        scenario_id=result.scenario_id,
        repeat=repeat,
        status=status,
        seconds=round(s, 2),
        error=error,
    )


FINISHED_OK = {RunStatus.SUCCEEDED, RunStatus.PARTIAL, RunStatus.WAITING_APPROVAL}


@dataclass
class ApiDiagnoser:
    """IncidentPilot (planner, investigators, critic) through its HTTP API.

    Start the API with ``INCIDENTPILOT_LLM_TEMPERATURE=0`` so repeats are comparable. A run
    that waits for a fix approval counts as finished: the diagnosis is already in its report.
    """

    base_url: str = "http://127.0.0.1:8800"
    timeout_s: float = 600.0
    poll_s: float = 3.0
    name: str = MULTI_AGENT
    client: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=30.0))
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep

    def diagnose(self, scenario: ScenarioResult, repeat: int) -> Diagnosis:
        started = self.monotonic()
        try:
            alert = alert_of(scenario)
            key = f"bench-{scenario.scenario_id}-{repeat}-{uuid.uuid4().hex[:8]}"
            response = self.client.post(
                f"{self.base_url}/v1/runs",
                json={"alert": alert.model_dump(mode="json")},
                headers={"Idempotency-Key": key},
            )
            response.raise_for_status()
            run_id = str(response.json()["id"])
            report = self._wait(run_id, started)
        except (httpx.HTTPError, NoAlertError, KeyError, ValueError) as exc:
            return _failed(
                self.name, scenario, repeat, "error", repr(exc), self.monotonic() - started
            )
        seconds = round(self.monotonic() - started, 2)
        if report is None:
            return _failed(
                self.name, scenario, repeat, "timeout", f"run {run_id} still running", seconds
            )
        quality = report.evidence_quality
        return Diagnosis(
            system=self.name,
            scenario_id=scenario.scenario_id,
            repeat=repeat,
            status="ok" if report.status in FINISHED_OK else "failed",
            candidates=[
                Candidate(
                    service=f.service,
                    category=f.category.value if f.category else None,
                    confidence=f.confidence,
                    claim=f.claim,
                )
                for f in report.findings
            ],
            cited_evidence=quality.cited,
            supported_evidence=quality.supported,
            seconds=seconds,
            tokens=report.usage.tokens,
            cost_usd=report.usage.cost_usd,
            run_id=run_id,
            error=report.reason,
        )

    def _wait(self, run_id: str, started: float) -> Report | None:
        while True:
            response = self.client.get(f"{self.base_url}/v1/runs/{run_id}/report")
            response.raise_for_status()
            report = Report.model_validate(response.json())
            if report.complete or report.status is RunStatus.WAITING_APPROVAL:
                return report
            if self.monotonic() - started > self.timeout_s:
                return None
            self.sleep(self.poll_s)


Investigate = Callable[[Alert], Coroutine[Any, Any, BaselineResult]]


async def live_baseline(alert: Alert) -> BaselineResult:
    """The baseline with the real Groq client and both MCP tool servers, at temperature 0."""
    from incidentpilot.agents.single_agent import SingleAgentBaseline
    from incidentpilot.bootstrap import llm_client, tool_port

    async with llm_client() as llm, tool_port() as tools:
        return await SingleAgentBaseline(llm=llm, tools=tools, temperature=0.0).investigate(alert)


@dataclass
class BaselineDiagnoser:
    """The single-agent baseline: one prompt, every tool, no plan and no critic."""

    investigate: Investigate = live_baseline
    name: str = SINGLE_AGENT
    monotonic: Callable[[], float] = time.monotonic

    def diagnose(self, scenario: ScenarioResult, repeat: int) -> Diagnosis:
        started = self.monotonic()
        try:
            result = asyncio.run(self.investigate(alert_of(scenario)))
        except Exception as exc:  # any failure is that repeat's result, not the bench's
            return _failed(
                self.name, scenario, repeat, "error", repr(exc), self.monotonic() - started
            )
        return Diagnosis(
            system=self.name,
            scenario_id=scenario.scenario_id,
            repeat=repeat,
            status="failed" if result.error else "ok",
            candidates=[
                Candidate(
                    service=h.service,
                    category=h.category.value if h.category else None,
                    confidence=h.confidence,
                    claim=h.claim,
                )
                for h in result.hypotheses
            ],
            cited_evidence=len(result.cited),
            supported_evidence=len(result.supported),
            seconds=round(self.monotonic() - started, 2),
            tokens=result.usage.total_tokens,
            cost_usd=result.cost_usd,
            error=result.error,
        )


def by_name(names: list[str], api_url: str) -> list[Any]:
    """The diagnosers named on the command line, in that order."""
    known: dict[str, Callable[[], Any]] = {
        MULTI_AGENT: lambda: ApiDiagnoser(base_url=api_url),
        SINGLE_AGENT: BaselineDiagnoser,
    }
    unknown = [n for n in names if n not in known]
    if unknown:
        raise ValueError(f"unknown system(s) {unknown}; choose from {sorted(known)}")
    return [known[n]() for n in names]
