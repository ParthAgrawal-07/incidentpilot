from decimal import Decimal

import pytest

from incidentpilot.domain.budget import Budget, BudgetExceededError, BudgetLimit, Usage
from incidentpilot.orchestrator import BudgetTracker
from tests.support.orchestration import ManualMonotonic


def tracker(budget: Budget, spent: Usage | None = None) -> tuple[BudgetTracker, ManualMonotonic]:
    clock = ManualMonotonic()
    return BudgetTracker(budget, spent or Usage(), clock), clock


def test_charges_add_up() -> None:
    t, _ = tracker(Budget())
    t.charge(Usage(tokens=10, cost_usd=Decimal("0.01")))
    t.charge(Usage(tokens=5, steps=1))
    assert t.usage() == Usage(tokens=15, cost_usd=Decimal("0.01"), steps=1)
    assert t.budget == Budget()


def test_charge_past_a_limit_raises_but_still_records() -> None:
    t, _ = tracker(Budget(max_tokens=10))
    with pytest.raises(BudgetExceededError) as err:
        t.charge(Usage(tokens=11))
    assert err.value.limit is BudgetLimit.TOKENS
    assert t.usage().tokens == 11


def test_charge_up_to_the_limit_is_allowed_but_exhausts() -> None:
    t, _ = tracker(Budget(max_tokens=10))
    t.charge(Usage(tokens=10))
    assert t.exhausted() is BudgetLimit.TOKENS


def test_wall_time_comes_from_the_clock_plus_time_used_before() -> None:
    t, clock = tracker(Budget(max_wall_s=100), Usage(wall_s=30))
    clock.advance(20)
    assert t.usage().wall_s == 50
    assert t.remaining_wall_s() == 50
    clock.advance(60)
    assert t.remaining_wall_s() == 0
    assert t.exhausted() is BudgetLimit.WALL_TIME


def test_charged_wall_time_is_ignored_since_the_clock_measures_it() -> None:
    t, _ = tracker(Budget())
    t.charge(Usage(wall_s=99))
    assert t.usage().wall_s == 0


def test_unlimited_remaining_values_are_none() -> None:
    t, _ = tracker(Budget())
    assert t.remaining_wall_s() is None
    assert t.remaining_tokens() is None
    assert t.exhausted() is None


def test_remaining_tokens() -> None:
    t, _ = tracker(Budget(max_tokens=100), Usage(tokens=40))
    assert t.remaining_tokens() == 60
