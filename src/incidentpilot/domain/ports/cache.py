"""Cache port: a short-lived key-value store for repeated work (IP-27, ADR-0034)."""

from typing import Protocol


class Cache(Protocol):
    """Strings by key, each kept for its own time to live, plus named counters.

    A missing or expired key reads as None. Counters only go up; ``counters`` returns every
    counter by name, so hit and miss totals can be exported as metrics.
    """

    async def get(self, key: str) -> str | None:
        """The value stored under ``key``, or None if there is none or it expired."""
        ...

    async def put(self, key: str, value: str, ttl_s: float) -> None:
        """Store ``value`` under ``key`` for ``ttl_s`` seconds, replacing any earlier value."""
        ...

    async def count(self, name: str) -> None:
        """Add one to the counter ``name``."""
        ...

    async def counters(self) -> dict[str, int]:
        """Every counter by name."""
        ...
