"""Time port, so tests can freeze time instead of patching datetime."""

from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    """Source of the current time (always timezone-aware UTC)."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        ...
