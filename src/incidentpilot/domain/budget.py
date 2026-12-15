"""Budgets: how much a run may spend in tokens, money, steps and wall time.

``Usage`` is what has been spent; ``Budget`` holds the limits. A limit left as None is not
enforced. Money is a Decimal so cents never drift through float rounding (NFR-3).
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class BudgetLimit(StrEnum):
    """Which limit a run ran out of; recorded as the reason a run ended PARTIAL."""

    TOKENS = "tokens"
    COST = "cost"
    STEPS = "steps"
    WALL_TIME = "wall_time"


class Usage(BaseModel):
    """Resources spent so far, or by one call. Add two usages with ``+``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tokens: int = Field(default=0, ge=0)
    cost_usd: Decimal = Field(default=Decimal(0), ge=0)
    steps: int = Field(default=0, ge=0)
    wall_s: float = Field(default=0.0, ge=0)

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            tokens=self.tokens + other.tokens,
            cost_usd=self.cost_usd + other.cost_usd,
            steps=self.steps + other.steps,
            wall_s=self.wall_s + other.wall_s,
        )


class BudgetExceededError(Exception):
    """Raised by whoever enforces a budget when a charge would go past a limit."""

    def __init__(self, limit: BudgetLimit, usage: Usage) -> None:
        super().__init__(f"{limit} budget exhausted")
        self.limit = limit
        self.usage = usage


class Budget(BaseModel):
    """Limits for one run. Checked in a fixed order: tokens, cost, steps, wall time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_tokens: int | None = Field(default=None, ge=0)
    max_cost_usd: Decimal | None = Field(default=None, ge=0)
    max_steps: int | None = Field(default=None, ge=0)
    max_wall_s: float | None = Field(default=None, ge=0)

    def exceeded_by(self, usage: Usage) -> BudgetLimit | None:
        """The first limit that usage has gone past, or None while every limit holds."""
        for limit, spent, cap in self._pairs(usage):
            if cap is not None and spent > cap:
                return limit
        return None

    def exhausted_by(self, usage: Usage) -> BudgetLimit | None:
        """The first limit with no room left (spent at or past it), or None.

        A scheduler starts no new step once this returns a limit.
        """
        for limit, spent, cap in self._pairs(usage):
            if cap is not None and spent >= cap:
                return limit
        return None

    def remaining_tokens(self, usage: Usage) -> int | None:
        """Tokens still available (never negative), or None when tokens are unlimited."""
        if self.max_tokens is None:
            return None
        return max(self.max_tokens - usage.tokens, 0)

    def _pairs(
        self, usage: Usage
    ) -> tuple[tuple[BudgetLimit, Decimal | float, Decimal | float | None], ...]:
        return (
            (BudgetLimit.TOKENS, usage.tokens, self.max_tokens),
            (BudgetLimit.COST, usage.cost_usd, self.max_cost_usd),
            (BudgetLimit.STEPS, usage.steps, self.max_steps),
            (BudgetLimit.WALL_TIME, usage.wall_s, self.max_wall_s),
        )
