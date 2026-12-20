import random

import pytest
from pydantic import ValidationError

from demo.common.faults import FaultInjector, FaultSpec, FaultType


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def faults(clock: FakeClock) -> FaultInjector:
    return FaultInjector(clock=clock, rng=random.Random(7))


def test_no_faults_means_no_effects(faults: FaultInjector) -> None:
    assert faults.active() == []
    assert faults.extra_latency_s() == 0
    assert not faults.should_fail()
    assert faults.leak_memory() == 0
    assert faults.config_override() is None
    assert not faults.dependency_times_out("payments")
    assert faults.extra_query_s() == 0


def test_defaults_fill_missing_params(faults: FaultInjector) -> None:
    fault = faults.inject(FaultSpec(type=FaultType.LATENCY))
    assert fault.params == {"ms": 800.0}
    assert faults.extra_latency_s() == pytest.approx(0.8)


def test_request_params_override_defaults(faults: FaultInjector) -> None:
    faults.inject(FaultSpec(type=FaultType.SLOW_QUERY, params={"ms": 250}))
    assert faults.extra_query_s() == pytest.approx(0.25)


def test_fault_expires_after_duration(faults: FaultInjector, clock: FakeClock) -> None:
    faults.inject(FaultSpec(type=FaultType.LATENCY, duration_s=10))
    clock.now = 9.9
    assert faults.extra_latency_s() > 0
    clock.now = 10.0
    assert faults.extra_latency_s() == 0
    assert faults.active() == []


def test_error_rate_matches_requested_rate(faults: FaultInjector) -> None:
    faults.inject(FaultSpec(type=FaultType.ERROR_RATE, params={"rate": 0.3}))
    failures = sum(faults.should_fail() for _ in range(5000))
    assert 0.27 < failures / 5000 < 0.33


@pytest.mark.parametrize("rate", [0.0, 1.0])
def test_error_rate_edges(faults: FaultInjector, rate: float) -> None:
    faults.inject(FaultSpec(type=FaultType.ERROR_RATE, params={"rate": rate}))
    assert all(faults.should_fail() == bool(rate) for _ in range(100))


def test_memory_leak_grows_and_clear_frees_it(faults: FaultInjector) -> None:
    faults.inject(FaultSpec(type=FaultType.MEMORY_LEAK, params={"mb_per_request": 0.5}))
    faults.leak_memory()
    assert faults.leak_memory() == 1024 * 1024
    faults.clear()
    assert faults.leak_memory() == 0


def test_memory_is_freed_when_leak_expires(faults: FaultInjector, clock: FakeClock) -> None:
    faults.inject(FaultSpec(type=FaultType.MEMORY_LEAK, params={"mb_per_request": 1}, duration_s=5))
    faults.leak_memory()
    clock.now = 6
    assert faults.leak_memory() == 0


def test_bad_config_override(faults: FaultInjector) -> None:
    faults.inject(FaultSpec(type=FaultType.BAD_CONFIG, params={"key": "unit_price", "value": "x"}))
    assert faults.config_override() == ("unit_price", "x")


@pytest.mark.parametrize(("target", "expected"), [("*", True), ("payments", True), ("x", False)])
def test_dependency_timeout_targets(faults: FaultInjector, target: str, expected: bool) -> None:
    faults.inject(FaultSpec(type=FaultType.DEPENDENCY_TIMEOUT, params={"target": target}))
    assert faults.dependency_times_out("payments") is expected


def test_faults_of_different_types_stack(faults: FaultInjector) -> None:
    faults.inject(FaultSpec(type=FaultType.LATENCY))
    faults.inject(FaultSpec(type=FaultType.SLOW_QUERY))
    assert {f.type for f in faults.active()} == {FaultType.LATENCY, FaultType.SLOW_QUERY}


@pytest.mark.parametrize(
    "body",
    [
        {"type": "meteor"},
        {"type": "latency", "duration_s": 0},
        {"type": "latency", "duration_s": 3601},
        {"type": "latency", "colour": "red"},
    ],
)
def test_invalid_fault_specs_are_rejected(body: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        FaultSpec.model_validate(body)


def test_telemetry_faults_are_off_until_injected(faults: FaultInjector) -> None:
    assert not faults.logs_quiet()
    assert not faults.metrics_quiet()
    assert faults.noise_message() is None
    faults.inject(FaultSpec(type=FaultType.QUIET_LOGS))
    faults.inject(FaultSpec(type=FaultType.QUIET_METRICS))
    assert faults.logs_quiet()
    assert faults.metrics_quiet()


def test_log_noise_hits_about_its_rate_with_its_message(faults: FaultInjector) -> None:
    faults.inject(FaultSpec(type=FaultType.LOG_NOISE, params={"message": "boom", "rate": 0.5}))
    hits = [faults.noise_message() for _ in range(400)]
    assert set(hits) == {"boom", None}
    assert 140 < hits.count("boom") < 260
    faults.inject(FaultSpec(type=FaultType.LOG_NOISE, params={"rate": 1.0}))
    assert faults.noise_message() == "cache refresh failed: connection reset"


def test_reinjecting_an_expired_leak_does_not_revive_it(
    faults: FaultInjector, clock: FakeClock
) -> None:
    spec = FaultSpec(type=FaultType.MEMORY_LEAK, duration_s=1)
    faults.inject(spec)
    assert faults.leak_memory() == 1024 * 1024
    clock.now = 1
    faults.inject(spec)
    assert faults.leak_memory() == 1024 * 1024
