"""Runs one catalog scenario end to end and records what the alert looked like.

The runner only talks to two narrow ports, so it can be tested without Docker:

* ``Stack``: the running demo + observability stack (faults, containers, alerts).
* ``LoadGenerator``: steady traffic through the gateway, so the symptoms show up in metrics.

Real adapters live in ``benchmark/stack.py``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from benchmark.catalog import (
    CodeChangeStep,
    ExpectedAlert,
    FaultStep,
    RootCause,
    Scenario,
    Step,
    StopServiceStep,
)


class Stack(Protocol):
    """The running demo and observability stack."""

    def demo_alerts_active(self) -> list[str]:
        """Names of demo alerts that Prometheus has pending or firing right now."""
        ...

    def clear_alerts(self) -> None: ...
    def received_alerts(self) -> list[dict[str, Any]]:
        """Entries recorded by the alert sink: ``{"received_at": ..., "payload": {...}}``."""
        ...

    def inject_fault(self, step: FaultStep, duration_s: float) -> None: ...
    def clear_faults(self) -> None: ...
    def apply_patch(self, patch: Path) -> None: ...
    def revert_patch(self, patch: Path) -> None: ...
    def rebuild(self, service: str) -> None: ...
    def stop_service(self, service: str) -> None: ...
    def start_service(self, service: str) -> None: ...


class LoadGenerator(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...


Status = Literal["alerted", "timeout", "error"]


class ScenarioResult(BaseModel):
    """What one run produced. Saved as JSON and later used to score IncidentPilot's diagnosis."""

    model_config = ConfigDict(frozen=True)

    scenario_id: str
    status: Status
    started_at: datetime
    injected_at: datetime | None
    seconds_to_alert: float | None
    expected_alert: ExpectedAlert
    alert: dict[str, Any] | None
    webhook_payload: dict[str, Any] | None
    injection: list[Step]
    ground_truth: RootCause
    error: str | None = None


@dataclass
class RunnerSettings:
    alert_timeout_s: float = 240.0
    quiet_timeout_s: float = 300.0
    warmup_s: float = 20.0
    poll_s: float = 3.0
    fault_duration_s: float = 600.0


def matching_alert(
    entries: list[dict[str, Any]], expected: ExpectedAlert
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return (alert, webhook payload) of the first firing alert that matches, if any."""
    for entry in entries:
        payload = entry.get("payload", {})
        for alert in payload.get("alerts", []):
            labels = alert.get("labels", {})
            if (
                alert.get("status") == "firing"
                and labels.get("alertname") == expected.alertname
                and labels.get("service") == expected.service
            ):
                return alert, payload
    return None


class StackNotQuietError(RuntimeError):
    """Alerts from an earlier run are still active, so this run would not be clean."""


@dataclass
class ScenarioRunner:
    stack: Stack
    load: LoadGenerator
    catalog_dir: Path
    settings: RunnerSettings = field(default_factory=RunnerSettings)
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = print

    def run(
        self,
        scenario: Scenario,
        during: Callable[[ScenarioResult], None] | None = None,
    ) -> ScenarioResult:
        """Inject the scenario, wait for its alert, then undo it.

        ``during`` is called with the alerted result while the fault is still active (the
        eval runner diagnoses the incident there). An exception in it is recorded as an error.
        """
        started_at = self.now()
        injected_at: datetime | None = None
        applied: list[Step] = []
        try:
            self._wait_until_quiet()
            self.load.start()
            warmup = self.settings.warmup_s if scenario.warmup_s is None else scenario.warmup_s
            self.log(f"[{scenario.id}] warming up for {warmup:.0f}s")
            self.sleep(warmup)
            self.stack.clear_alerts()
            for step in scenario.injection:
                self._apply(step, applied)
            injected_at = self.now()
            injected_mono = self.monotonic()
            self.log(f"[{scenario.id}] injected; waiting for {scenario.expected_alert}")
            found = self._wait_for_alert(scenario.expected_alert)
            if found is None:
                return self._result(scenario, "timeout", started_at, injected_at)
            alert, payload = found
            result = self._result(
                scenario,
                "alerted",
                started_at,
                injected_at,
                seconds=round(self.monotonic() - injected_mono, 1),
                alert=alert,
                payload=payload,
            )
            if during is not None:
                during(result)
            return result
        except Exception as exc:  # recorded in the result, cleanup still runs
            return self._result(scenario, "error", started_at, injected_at, error=repr(exc))
        finally:
            self.load.stop()
            self._undo(applied)

    def _wait_until_quiet(self) -> None:
        deadline = self.monotonic() + self.settings.quiet_timeout_s
        while active := self.stack.demo_alerts_active():
            if self.monotonic() > deadline:
                msg = f"alerts still active from an earlier run: {sorted(set(active))}"
                raise StackNotQuietError(msg)
            self.sleep(self.settings.poll_s)

    def _wait_for_alert(
        self, expected: ExpectedAlert
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        deadline = self.monotonic() + self.settings.alert_timeout_s
        while self.monotonic() <= deadline:
            found = matching_alert(self.stack.received_alerts(), expected)
            if found is not None:
                return found
            self.sleep(self.settings.poll_s)
        return None

    def _apply(self, step: Step, applied: list[Step]) -> None:
        """Apply one step, recording it as soon as there is something to undo."""
        match step:
            case FaultStep():
                applied.append(step)
                self.stack.inject_fault(step, self.settings.fault_duration_s)
            case CodeChangeStep():
                self.stack.apply_patch(self.catalog_dir / step.patch)
                applied.append(step)  # the patch is in the tree now, even if the rebuild fails
                self.stack.rebuild(step.service)
            case StopServiceStep():
                applied.append(step)
                self.stack.stop_service(step.service)

    def _undo(self, applied: list[Step]) -> None:
        """Put the stack back as it was, even if one undo step fails."""
        errors: list[str] = []
        actions: list[Callable[[], None]] = [self.stack.clear_faults]
        for step in reversed(applied):
            match step:
                case CodeChangeStep(service=service, patch=patch):
                    actions += [
                        partial(self.stack.revert_patch, self.catalog_dir / patch),
                        partial(self.stack.rebuild, service),
                    ]
                case StopServiceStep(service=service):
                    actions.append(partial(self.stack.start_service, service))
                case FaultStep():
                    pass
        for action in actions:
            try:
                action()
            except Exception as exc:  # keep undoing the rest
                errors.append(repr(exc))
        if errors:
            self.log(f"cleanup problems: {errors}")

    def _result(
        self,
        scenario: Scenario,
        status: Status,
        started_at: datetime,
        injected_at: datetime | None,
        *,
        seconds: float | None = None,
        alert: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> ScenarioResult:
        return ScenarioResult(
            scenario_id=scenario.id,
            status=status,
            started_at=started_at,
            injected_at=injected_at,
            seconds_to_alert=seconds,
            expected_alert=scenario.expected_alert,
            alert=alert,
            webhook_payload=payload,
            injection=scenario.injection,
            ground_truth=scenario.root_cause,
            error=error,
        )


def save_result(result: ScenarioResult, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = result.started_at.strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"{stamp}-{result.scenario_id}.json"
    path.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path
