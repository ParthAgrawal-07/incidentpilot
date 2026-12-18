"""ScenarioRunner against fakes: ordering, alert matching, timeouts and cleanup."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from benchmark.catalog import Catalog, ExpectedAlert, FaultStep, load_catalog
from benchmark.runner import RunnerSettings, ScenarioRunner, matching_alert, save_result


def _entry(alertname: str, service: str, status: str = "firing") -> dict[str, Any]:
    alert = {"status": status, "labels": {"alertname": alertname, "service": service}}
    return {"received_at": "t", "payload": {"status": status, "alerts": [alert]}}


@dataclass
class FakeStack:
    calls: list[str] = field(default_factory=list)
    active: list[list[str]] = field(default_factory=list)  # one answer per poll, last repeats
    alerts_after_polls: int = 1
    alert: dict[str, Any] | None = None
    fail_on: str | None = None
    _polls: int = 0

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name == self.fail_on:
            raise RuntimeError(f"{name} failed")

    def demo_alerts_active(self) -> list[str]:
        if not self.active:
            return []
        return self.active.pop(0) if len(self.active) > 1 else self.active[0]

    def clear_alerts(self) -> None:
        self._call("clear_alerts")

    def received_alerts(self) -> list[dict[str, Any]]:
        self._polls += 1
        return [self.alert] if self.alert and self._polls >= self.alerts_after_polls else []

    def inject_fault(self, step: FaultStep, duration_s: float) -> None:
        self._call(f"inject:{step.service}:{step.type.value}")

    def clear_faults(self) -> None:
        self._call("clear_faults")

    def apply_patch(self, patch: Path) -> None:
        self._call(f"apply:{patch.name}")

    def revert_patch(self, patch: Path) -> None:
        self._call(f"revert:{patch.name}")

    def rebuild(self, service: str) -> None:
        self._call(f"rebuild:{service}")

    def stop_service(self, service: str) -> None:
        self._call(f"stop:{service}")

    def start_service(self, service: str) -> None:
        self._call(f"start:{service}")


@dataclass
class FakeLoad:
    calls: list[str]

    def start(self) -> None:
        self.calls.append("load:start")

    def stop(self) -> None:
        self.calls.append("load:stop")


class FakeTime:
    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return load_catalog()


def _runner(stack: FakeStack, clock: FakeTime, **settings: float) -> ScenarioRunner:
    return ScenarioRunner(
        stack=stack,
        load=FakeLoad(stack.calls),
        catalog_dir=Path("/catalog"),
        settings=RunnerSettings(warmup_s=10, poll_s=3, **settings),
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        now=lambda: datetime(2026, 12, 15, tzinfo=UTC),
        log=lambda _msg: None,
    )


def test_fault_scenario_records_alert_and_cleans_up(catalog: Catalog) -> None:
    scenario = catalog.get("payments-error-rate")
    stack = FakeStack(alert=_entry("HighErrorRate", "payments"), alerts_after_polls=3)
    clock = FakeTime()

    result = _runner(stack, clock).run(scenario)

    assert result.status == "alerted"
    assert result.alert is not None
    assert result.alert["labels"] == {"alertname": "HighErrorRate", "service": "payments"}
    assert result.seconds_to_alert == 6.0  # two polls of 3 s before the alert arrived
    assert result.ground_truth.service == "payments"
    assert stack.calls == [
        "load:start",
        "clear_alerts",
        "inject:payments:error_rate",
        "load:stop",
        "clear_faults",
    ]


def test_code_change_is_rebuilt_then_reverted(catalog: Catalog) -> None:
    scenario = catalog.get("payments-bad-commit-fee-fraction")
    stack = FakeStack(alert=_entry("HighErrorRate", "payments"))

    result = _runner(stack, FakeTime()).run(scenario)

    assert result.status == "alerted"
    assert stack.calls == [
        "load:start",
        "clear_alerts",
        "apply:payments-fee-fraction.patch",
        "rebuild:payments",
        "load:stop",
        "clear_faults",
        "revert:payments-fee-fraction.patch",
        "rebuild:payments",
    ]


def test_stopped_service_is_started_again(catalog: Catalog) -> None:
    stack = FakeStack(alert=_entry("ServiceDown", "payments"))

    _runner(stack, FakeTime()).run(catalog.get("payments-down"))

    assert stack.calls[-3:] == ["load:stop", "clear_faults", "start:payments"]


def test_timeout_when_only_other_alerts_fire(catalog: Catalog) -> None:
    stack = FakeStack(alert=_entry("HighErrorRate", "orders"))
    clock = FakeTime()

    result = _runner(stack, clock, alert_timeout_s=30).run(catalog.get("payments-error-rate"))

    assert result.status == "timeout"
    assert result.alert is None
    assert result.injected_at is not None
    assert stack.calls[-1] == "clear_faults"


def test_waits_for_earlier_alerts_to_clear_first(catalog: Catalog) -> None:
    stack = FakeStack(
        active=[["HighLatency"], ["HighLatency"], []], alert=_entry("HighErrorRate", "payments")
    )
    clock = FakeTime()

    result = _runner(stack, clock).run(catalog.get("payments-error-rate"))

    assert result.status == "alerted"
    assert clock.t >= 6 + 10  # two quiet polls, then warm-up


def test_gives_up_when_stack_never_quiet(catalog: Catalog) -> None:
    stack = FakeStack(active=[["MemoryGrowth"]])

    result = _runner(stack, FakeTime(), quiet_timeout_s=9).run(catalog.get("orders-memory-leak"))

    assert result.status == "error"
    assert result.error is not None
    assert "MemoryGrowth" in result.error
    assert "inject:orders:memory_leak" not in stack.calls


def test_failed_injection_is_an_error_and_still_cleans_up(catalog: Catalog) -> None:
    stack = FakeStack(fail_on="rebuild:inventory")

    result = _runner(stack, FakeTime()).run(catalog.get("inventory-bad-commit-n-plus-one"))

    assert result.status == "error"
    assert result.error is not None
    assert "rebuild:inventory failed" in result.error
    # The patch was applied before the rebuild failed, so it is reverted and rebuilt again.
    assert stack.calls[-3:] == [
        "clear_faults",
        "revert:inventory-per-warehouse-queries.patch",
        "rebuild:inventory",
    ]


def test_cleanup_keeps_going_when_one_undo_fails(catalog: Catalog) -> None:
    stack = FakeStack(alert=_entry("HighErrorRate", "payments"), fail_on="clear_faults")

    _runner(stack, FakeTime()).run(catalog.get("payments-bad-commit-fee-fraction"))

    assert stack.calls[-2:] == ["revert:payments-fee-fraction.patch", "rebuild:payments"]


def test_matching_alert_ignores_resolved_and_other_services() -> None:
    expected = ExpectedAlert(alertname="HighLatency", service="inventory")
    entries = [
        _entry("HighLatency", "inventory", status="resolved"),
        _entry("HighLatency", "orders"),
        _entry("HighLatency", "inventory"),
    ]

    found = matching_alert(entries, expected)

    assert found is not None
    assert found[0]["labels"]["service"] == "inventory"
    assert matching_alert(entries[:2], expected) is None


def test_save_result_writes_json(catalog: Catalog, tmp_path: Path) -> None:
    stack = FakeStack(alert=_entry("HighErrorRate", "payments"))
    result = _runner(stack, FakeTime()).run(catalog.get("payments-error-rate"))

    path = save_result(result, tmp_path / "results")

    assert path.name == "20261215T000000Z-payments-error-rate.json"
    assert '"root_cause_service"' not in path.read_text()  # ground truth is nested, not flattened
    assert '"ground_truth"' in path.read_text()


def test_during_runs_while_the_fault_is_still_active(catalog: Catalog) -> None:
    stack = FakeStack(alert=_entry("HighErrorRate", "payments"))
    seen: list[str] = []

    def during(result: object) -> None:
        seen.append(getattr(result, "status", ""))
        stack.calls.append("diagnose")

    result = _runner(stack, FakeTime()).run(catalog.get("payments-error-rate"), during=during)

    assert result.status == "alerted"
    assert seen == ["alerted"]
    assert stack.calls.index("diagnose") < stack.calls.index("clear_faults")


def test_a_failure_during_diagnosis_is_an_error_and_the_fault_is_cleared(
    catalog: Catalog,
) -> None:
    stack = FakeStack(alert=_entry("HighErrorRate", "payments"))

    def during(_result: object) -> None:
        raise RuntimeError("diagnoser crashed")

    result = _runner(stack, FakeTime()).run(catalog.get("payments-error-rate"), during=during)

    assert result.status == "error"
    assert result.error is not None
    assert "diagnoser crashed" in result.error
    assert stack.calls[-1] == "clear_faults"


def test_during_is_not_called_without_an_alert(catalog: Catalog) -> None:
    stack = FakeStack()
    called: list[object] = []

    result = _runner(stack, FakeTime(), alert_timeout_s=9).run(
        catalog.get("payments-error-rate"), during=called.append
    )

    assert result.status == "timeout"
    assert called == []


def test_a_scenario_warmup_overrides_the_default(catalog: Catalog) -> None:
    scenario = catalog.get("payments-error-rate").model_copy(update={"warmup_s": 90.0})
    stack = FakeStack(alert=_entry("HighErrorRate", "payments"))
    clock = FakeTime()

    _runner(stack, clock).run(scenario)

    assert clock.t >= 90  # the runner's own warm-up is 10 s
