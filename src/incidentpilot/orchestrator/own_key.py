"""Steps of a run that brought its own model API key use that key (ADR-0037)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from uuid import UUID

from pydantic import SecretStr

from incidentpilot.domain.ports.run_keys import RunKeyStore
from incidentpilot.domain.run import StepResult
from incidentpilot.orchestrator.context import StepContext, StepHandler

Handlers = Mapping[str, StepHandler]


class OwnKeyHandlers:
    """Picks, per run, the server's handlers or ones built with the run's own key."""

    def __init__(
        self, default: Handlers, keys: RunKeyStore, build: Callable[[SecretStr], Handlers]
    ) -> None:
        self._default = default
        self._keys = keys
        self._build = build
        self._lock = asyncio.Lock()
        self._held: tuple[UUID, Handlers] | None = None

    def handlers(self) -> Handlers:
        return {action: _OwnKeyStep(self, action) for action in self._default}

    async def for_run(self, run_id: UUID) -> Handlers:
        """One set of handlers per run, so its steps share one client-side rate limit."""
        async with self._lock:
            if self._held is not None and self._held[0] != run_id:
                self._held = None
            key = await self._keys.get(run_id)
            if key is None:
                return self._default
            if self._held is None:
                self._held = (run_id, self._build(key))
            return self._held[1]


class _OwnKeyStep:
    def __init__(self, source: OwnKeyHandlers, action: str) -> None:
        self._source = source
        self._action = action

    async def __call__(self, ctx: StepContext) -> StepResult:
        handlers = await self._source.for_run(ctx.run_id)
        return await handlers[self._action](ctx)
