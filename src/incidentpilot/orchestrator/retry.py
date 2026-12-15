"""Retry delays: exponential backoff with full jitter."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class RetryPolicy:
    """Delay before attempt n+1 is a random value in [0, min(cap, base * multiplier**(n-1))].

    Full jitter spreads retries of many steps over time, so they do not hit a struggling
    service in lockstep. ``random`` returns a float in [0, 1) and is injectable for tests.
    """

    base_delay_s: float = 0.5
    multiplier: float = 2.0
    max_delay_s: float = 10.0

    def __post_init__(self) -> None:
        if self.base_delay_s < 0 or self.max_delay_s < 0:
            msg = "delays cannot be negative"
            raise ValueError(msg)
        if self.multiplier < 1:
            msg = "multiplier must be at least 1"
            raise ValueError(msg)

    def ceiling(self, failed_attempt: int) -> float:
        """Largest delay after the given failed attempt (1-based)."""
        if failed_attempt < 1:
            msg = "attempts are counted from 1"
            raise ValueError(msg)
        return min(self.max_delay_s, self.base_delay_s * self.multiplier ** (failed_attempt - 1))

    def delay(self, failed_attempt: int, random: Callable[[], float]) -> float:
        """Seconds to wait after the given failed attempt."""
        return random() * self.ceiling(failed_attempt)
