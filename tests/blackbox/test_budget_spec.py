"""Black-box: budget limits, from the IP-6 story and NFR-3.

A run has limits on tokens, cost, steps and wall time; a limit that is not set is not
enforced. Technique: boundary-value analysis around each limit (just under, at, just over).
"""

from decimal import Decimal

import pytest

from incidentpilot.domain.budget import Budget, BudgetLimit, Usage

CASES = [
    (Budget(max_tokens=1000), "tokens", 999, 1000, 1001, BudgetLimit.TOKENS),
    (
        Budget(max_cost_usd=Decimal("0.05")),
        "cost_usd",
        Decimal("0.0499"),
        Decimal("0.05"),
        Decimal("0.0501"),
        BudgetLimit.COST,
    ),
    (Budget(max_steps=8), "steps", 7, 8, 9, BudgetLimit.STEPS),
    (Budget(max_wall_s=120.0), "wall_s", 119.999, 120.0, 120.001, BudgetLimit.WALL_TIME),
]


@pytest.mark.parametrize(("budget", "field", "under", "at", "over", "limit"), CASES)
def test_limit_boundaries(
    budget: Budget, field: str, under: object, at: object, over: object, limit: BudgetLimit
) -> None:
    def usage(value: object) -> Usage:
        return Usage.model_validate({field: value})

    assert budget.exhausted_by(usage(under)) is None
    assert budget.exceeded_by(usage(under)) is None
    assert budget.exhausted_by(usage(at)) is limit
    assert budget.exceeded_by(usage(at)) is None
    assert budget.exhausted_by(usage(over)) is limit
    assert budget.exceeded_by(usage(over)) is limit


def test_zero_limit_allows_nothing() -> None:
    assert Budget(max_steps=0).exhausted_by(Usage()) is BudgetLimit.STEPS
