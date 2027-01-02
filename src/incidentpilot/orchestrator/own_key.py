"""Steps of a run that brought something of its own use that: a model API key (ADR-0037), or the
logs and metrics to read (ADR-0072)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from uuid import UUID

from pydantic import SecretStr

from incidentpilot.domain.material import Material
from incidentpilot.domain.ports.run_keys import RunKeyStore
from incidentpilot.domain.ports.run_material import RunMaterialGoneError, RunMaterialStore
from incidentpilot.domain.run import StepResult
from incidentpilot.orchestrator.context import StepContext, StepHandler

Handlers = Mapping[str, StepHandler]
Build = Callable[[SecretStr | None, Material | None], Handlers]


class OwnKeyHandlers:
    """Picks, per run, the server's handlers or ones built with what the run brought."""

    def __init__(
        self,
        default: Handlers,
        keys: RunKeyStore,
        build: Build,
        materials: RunMaterialStore | None = None,
    ) -> None:
        self._default = default
        self._keys = keys
        self._build = build
        self._materials = materials
        self._lock = asyncio.Lock()
        self._held: tuple[UUID, Handlers] | None = None

    def handlers(self) -> Handlers:
        return {action: _OwnKeyStep(self, action) for action in self._default}

    async def for_run(self, run_id: UUID, *, private: bool = False) -> Handlers:
        """One set of handlers per run, so its steps share one client-side rate limit.

        A ``private`` run never reads the server's own systems: without its material it fails."""
        async with self._lock:
            if self._held is not None and self._held[0] != run_id:
                self._held = None
            key = await self._keys.get(run_id)
            material = None if self._materials is None else await self._materials.get(run_id)
            if private and material is None:
                raise RunMaterialGoneError(run_id)
            if key is None and material is None:
                return self._default
            if self._held is None:
                self._held = (run_id, self._build(key, material))
            return self._held[1]


class _OwnKeyStep:
    def __init__(self, source: OwnKeyHandlers, action: str) -> None:
        self._source = source
        self._action = action

    async def __call__(self, ctx: StepContext) -> StepResult:
        private = ctx.step.inputs.get("private", False) is not False
        handlers = await self._source.for_run(ctx.run_id, private=private)
        return await handlers[self._action](ctx)
