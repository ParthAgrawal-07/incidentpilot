"""Live budget accounting for one run while it executes."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from incidentpilot.domain.budget import Budget, BudgetExceededError, BudgetLimit, Usage


class BudgetTracker:
    """Adds up what a run spends and says when a limit is hit.

    One tracker per execution, shared by every step (asyncio runs them on one thread, so no
    lock is needed). Wall time is measured with an injectable monotonic clock and added to the
    wall time the run had already used before a resume.
    """

    def __init__(
        self,
        budget: Budget,
        spent: Usage,
        monotonic: Callable[[], float],
    ) -> None:
        self._budget = budget
        self._spent = spent  # its wall_s is replaced by the clock reading in usage()
        self._wall_before = spent.wall_s
        self._monotonic = monotonic
        self._started = monotonic()
        self._reserved = 0
        self._released = asyncio.Event()

    @asynccontextmanager
    async def reserve(self, estimate: int) -> AsyncIterator[None]:
        """Wait when in-flight requests already need the remaining token capacity.

        The provider reports exact spend after each call. Allow one request to
        proceed on a tight budget and let the client shorten its output.
        """
        if self._budget.max_tokens is None:
            yield
            return
        while self._reserved and self._reserved + estimate > (self.remaining_tokens() or 0):
            await self._released.wait()
        self._reserved += estimate
        try:
            yield
        finally:
            self._reserved -= estimate
            self._released.set()
            self._released.clear()

    @property
    def budget(self) -> Budget:
        return self._budget

    def usage(self) -> Usage:
        """Everything spent so far, including wall time up to now."""
        wall = self._wall_before + (self._monotonic() - self._started)
        return self._spent.model_copy(update={"wall_s": wall})

    def charge(self, spent: Usage) -> None:
        """Record spend (tokens, cost, steps). Raise BudgetExceededError if it passed a limit.

        The spend is recorded even when it raises: the tokens were used either way.
        """
        self._spent = self._spent + spent
        limit = self._budget.exceeded_by(self.usage())
        if limit is not None:
            raise BudgetExceededError(limit, self.usage())

    def exhausted(self) -> BudgetLimit | None:
        """The first limit with no room left, or None. No new step starts once this is set."""
        return self._budget.exhausted_by(self.usage())

    def remaining_wall_s(self) -> float | None:
        """Wall seconds left, or None when wall time is unlimited."""
        if self._budget.max_wall_s is None:
            return None
        return max(self._budget.max_wall_s - self.usage().wall_s, 0.0)

    def remaining_tokens(self) -> int | None:
        """Tokens left, or None when tokens are unlimited. LLM calls use it to cap output."""
        return self._budget.remaining_tokens(self.usage())
