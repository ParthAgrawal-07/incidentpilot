"""Idempotency port: remember which run a request key already started."""

from typing import Protocol


class IdempotencyStore(Protocol):
    """Maps a request key (an Idempotency-Key header or an alert fingerprint) to a value.

    ``remember`` is atomic: of many calls with one key, exactly one stores its value and
    gets None back; every other call gets the stored value. Keys expire after ``ttl_s``.
    """

    async def remember(self, key: str, value: str, ttl_s: float) -> str | None:
        """Store ``value`` unless the key is taken. Return the value already stored, or None."""
        ...

    async def forget(self, key: str, value: str) -> None:
        """Remove the key, only if it still holds ``value`` (undo a request that failed)."""
        ...
