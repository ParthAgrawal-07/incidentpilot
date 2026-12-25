"""Request counter port: how many times a key was seen in the current time window (ADR-0050)."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Count:
    seen: int
    """Hits on the key in this window, this one included."""

    resets_in_s: float
    """Seconds until the window ends and the count starts again at 0."""


class RequestCounter(Protocol):
    async def hit(self, key: str, window_s: float) -> Count:
        """Count one request. A key's window starts with its first hit and lasts ``window_s``.

        Atomic: of many calls with one key, each gets a different ``seen``."""
        ...
