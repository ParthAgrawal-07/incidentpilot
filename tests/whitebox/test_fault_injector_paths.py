"""White-box: every path through the demo FaultInjector's expiry and lookup logic."""

import random

import pytest

from demo.common.faults import FaultInjector, FaultSpec, FaultType


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def injector(clock: FakeClock) -> FaultInjector:
    return FaultInjector(clock=clock, rng=random.Random(0))


def test_fault_is_active_until_expiry_then_dropped(
    injector: FaultInjector, clock: FakeClock
) -> None:
    injector.inject(FaultSpec(type=FaultType.LATENCY, duration_s=10))
    clock.now += 9.999
    assert injector.extra_latency_s() == pytest.approx(0.8)
    clock.now += 0.001  # expires_at <= now: boundary is inclusive
    assert injector.extra_latency_s() == 0.0
    assert injector.active() == []


def test_expired_memory_leak_releases_memory(injector: FaultInjector, clock: FakeClock) -> None:
    injector.inject(FaultSpec(type=FaultType.MEMORY_LEAK, params={"mb_per_request": 1}))
    assert injector.leak_memory() == 1024 * 1024
    clock.now += 301
    assert injector.leak_memory() == 0


def test_expiry_of_other_fault_keeps_leaked_memory(
    injector: FaultInjector, clock: FakeClock
) -> None:
    injector.inject(FaultSpec(type=FaultType.MEMORY_LEAK, duration_s=100))
    injector.inject(FaultSpec(type=FaultType.LATENCY, duration_s=1))
    injector.leak_memory()
    clock.now += 2
    assert injector.leak_memory() == 2 * 1024 * 1024


@pytest.mark.parametrize(("rate", "expected"), [(0.0, False), (1.0, True)])
def test_should_fail_both_branches(injector: FaultInjector, rate: float, expected: bool) -> None:
    injector.inject(FaultSpec(type=FaultType.ERROR_RATE, params={"rate": rate}))
    assert injector.should_fail() is expected


@pytest.mark.parametrize(
    ("target", "asked", "expected"),
    [("*", "payments", True), ("payments", "payments", True), ("payments", "orders", False)],
)
def test_dependency_timeout_target_matching(
    injector: FaultInjector, target: str, asked: str, expected: bool
) -> None:
    injector.inject(FaultSpec(type=FaultType.DEPENDENCY_TIMEOUT, params={"target": target}))
    assert injector.dependency_times_out(asked) is expected


def test_no_fault_paths_return_neutral_values(injector: FaultInjector) -> None:
    assert injector.config_override() is None
    assert injector.dependency_times_out("x") is False
    assert injector.extra_query_s() == 0.0
    assert injector.should_fail() is False
