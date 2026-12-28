"""FeatureFlags: what the API asks before it does something that can be switched off (ADR-0060)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping

from incidentpilot.domain.flags import DEFAULTS, Flag
from incidentpilot.domain.ports.flag_store import FlagStore

logger = logging.getLogger(__name__)

FRESH_S = 10.0
"""How old an answer may be, so a busy page does not ask Postgres on every request."""


class FeatureFlags:
    """Every flag at its default without a store. A store that does not answer changes nothing."""

    def __init__(
        self,
        store: FlagStore | None = None,
        *,
        fresh_s: float = FRESH_S,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._fresh_s = fresh_s
        self._monotonic = monotonic
        self._held: Mapping[Flag, bool] = {}
        self._until: float | None = None

    async def is_on(self, flag: Flag) -> bool:
        if self._store is not None and (self._until is None or self._monotonic() >= self._until):
            self._until = self._monotonic() + self._fresh_s
            try:
                self._held = await self._store.read()
            except Exception:
                # The last answer, or the defaults, are better than an error page.
                logger.warning("could not read the feature flags", exc_info=True)
        return self._held.get(flag, DEFAULTS[flag])
