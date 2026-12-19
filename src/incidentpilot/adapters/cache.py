"""In-memory Cache (IP-27): one process, entries expire by a monotonic clock."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable


class InMemoryCache:
    """A dict with expiry times. Expired entries are dropped when read, and once the cache
    holds ``max_entries``, every expired entry is dropped before a new one is added; if it is
    still full, the entry that expires first goes."""

    def __init__(
        self, *, max_entries: int = 10_000, monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        if max_entries < 1:
            msg = "max_entries must be at least 1"
            raise ValueError(msg)
        self._entries: dict[str, tuple[float, str]] = {}
        self._counters: Counter[str] = Counter()
        self._max = max_entries
        self._monotonic = monotonic

    async def get(self, key: str) -> str | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires, value = entry
        if expires <= self._monotonic():
            del self._entries[key]
            return None
        return value

    async def put(self, key: str, value: str, ttl_s: float) -> None:
        if ttl_s <= 0:
            return
        now = self._monotonic()
        if key not in self._entries and len(self._entries) >= self._max:
            self._entries = {k: e for k, e in self._entries.items() if e[0] > now}
            if len(self._entries) >= self._max:
                del self._entries[min(self._entries, key=lambda k: self._entries[k][0])]
        self._entries[key] = (now + ttl_s, value)

    async def count(self, name: str) -> None:
        self._counters[name] += 1

    async def counters(self) -> dict[str, int]:
        return dict(self._counters)
