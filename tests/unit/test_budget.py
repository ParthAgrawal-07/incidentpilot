from decimal import Decimal

import pytest
from pydantic import ValidationError

from incidentpilot.domain.budget import Budget, BudgetExceededError, BudgetLimit, Usage


def test_usage_starts_at_zero() -> None:
    assert Usage() == Usage(tokens=0, cost_usd=Decimal(0), steps=0, wall_s=0.0)


def test_usages_add_field_by_field() -> None:
    a = Usage(tokens=10, cost_usd=Decimal("0.001"), steps=1, wall_s=1.5)
    b = Usage(tokens=5, cost_usd=Decimal("0.002"), steps=2, wall_s=0.5)
    assert a + b == Usage(tokens=15, cost_usd=Decimal("0.003"), steps=3, wall_s=2.0)


def test_money_adds_without_float_drift() -> None:
    total = Usage()
    for _ in range(10):
        total += Usage(cost_usd=Decimal("0.1"))
    assert total.cost_usd == Decimal("1.0")


@pytest.mark.parametrize("field", ["tokens", "cost_usd", "steps", "wall_s"])
def test_usage_cannot_be_negative(field: str) -> None:
    with pytest.raises(ValidationError):
        Usage.model_validate({field: -1})


@pytest.mark.parametrize("field", ["max_tokens", "max_cost_usd", "max_steps", "max_wall_s"])
def test_limits_cannot_be_negative(field: str) -> None:
    with pytest.raises(ValidationError):
        Budget.model_validate({field: -1})


def test_unlimited_budget_never_runs_out() -> None:
    huge = Usage(tokens=10**9, cost_usd=Decimal(10**6), steps=10**6, wall_s=1e9)
    assert Budget().exceeded_by(huge) is None
    assert Budget().exhausted_by(huge) is None
    assert Budget().remaining_tokens(huge) is None


def test_exhausted_at_the_limit_exceeded_only_past_it() -> None:
    budget = Budget(max_tokens=100)
    assert budget.exhausted_by(Usage(tokens=99)) is None
    assert budget.exhausted_by(Usage(tokens=100)) is BudgetLimit.TOKENS
    assert budget.exceeded_by(Usage(tokens=100)) is None
    assert budget.exceeded_by(Usage(tokens=101)) is BudgetLimit.TOKENS


@pytest.mark.parametrize(
    ("budget", "usage", "limit"),
    [
        (Budget(max_cost_usd=Decimal("0.05")), Usage(cost_usd=Decimal("0.05")), BudgetLimit.COST),
        (Budget(max_steps=3), Usage(steps=3), BudgetLimit.STEPS),
        (Budget(max_wall_s=60), Usage(wall_s=60), BudgetLimit.WALL_TIME),
    ],
)
def test_each_limit_is_checked(budget: Budget, usage: Usage, limit: BudgetLimit) -> None:
    assert budget.exhausted_by(usage) is limit


def test_limits_are_reported_in_a_fixed_order() -> None:
    budget = Budget(max_tokens=1, max_cost_usd=Decimal(0), max_steps=0, max_wall_s=0)
    spent = Usage(tokens=5, cost_usd=Decimal(1), steps=5, wall_s=5)
    assert budget.exceeded_by(spent) is BudgetLimit.TOKENS
    assert budget.model_copy(update={"max_tokens": None}).exceeded_by(spent) is BudgetLimit.COST


def test_remaining_tokens_never_goes_negative() -> None:
    budget = Budget(max_tokens=100)
    assert budget.remaining_tokens(Usage(tokens=30)) == 70
    assert budget.remaining_tokens(Usage(tokens=130)) == 0


def test_budget_exceeded_error_carries_the_limit_and_usage() -> None:
    usage = Usage(tokens=7)
    err = BudgetExceededError(BudgetLimit.TOKENS, usage)
    assert str(err) == "tokens budget exhausted"
    assert (err.limit, err.usage) == (BudgetLimit.TOKENS, usage)
