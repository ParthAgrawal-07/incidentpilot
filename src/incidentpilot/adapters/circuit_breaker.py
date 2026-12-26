"""CircuitBreaker: stop calling a service that keeps failing (ADR-0052).

Closed, calls go through. After ``failures`` failed calls in a row it opens, and callers skip the
service at once instead of waiting for one more timeout. Every ``open_s`` one call is let through
as a trial: if it works the breaker closes, otherwise it stays open.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

FAILURES = 5
OPEN_S = 30.0


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        *,
        failures: int = FAILURES,
        open_s: float = OPEN_S,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if failures < 1 or open_s <= 0:
            msg = "a breaker needs at least 1 failure and more than 0 s"
            raise ValueError(msg)
        self.name = name
        self._failures = failures
        self._open_s = open_s
        self._monotonic = monotonic
        self._failed = 0
        self._next_trial: float | None = None

    @property
    def is_open(self) -> bool:
        return self._next_trial is not None

    def allow(self) -> bool:
        """Whether to make a call now. While open, true once every ``open_s``: the trial."""
        if self._next_trial is None:
            return True
        now = self._monotonic()
        if now < self._next_trial:
            return False
        self._next_trial = now + self._open_s
        return True

    def succeeded(self) -> None:
        """The service answered, even if it refused the request."""
        if self._next_trial is not None:
            logger.info("%s answers again; calls resume", self.name)
        self._failed = 0
        self._next_trial = None

    def failed(self) -> None:
        """No answer, or a server error."""
        self._failed += 1
        if self._failed < self._failures:
            return
        if self._next_trial is None:
            logger.warning(
                "%s failed %d times in a row; skipping it for %.0f s",
                self.name,
                self._failed,
                self._open_s,
            )
        self._next_trial = self._monotonic() + self._open_s
