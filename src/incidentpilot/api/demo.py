"""DemoService: the public live demo (ADR-0036).

A visitor picks one of a few fixed failures. The service breaks the demo shop, raises the alert
that failure causes and lets a normal run investigate it. Visitors never send text of their own,
only one demo runs at a time, and the number of demos per day and per visitor is capped, because
each one spends LLM quota.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from incidentpilot.api.salt import salted
from incidentpilot.api.service import RunNotFoundError, RunService
from incidentpilot.domain.flags import Flag
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.ports.demo_board import DemoBoard
from incidentpilot.domain.ports.demo_environment import DemoEnvironment

logger = logging.getLogger(__name__)

DAY_S = 24 * 3600.0
LOCK_KEY = "demo:running"
FAULT_MARGIN_S = 120.0
"""How much longer than the investigation the fault and the lock may last."""


class DemoStage(StrEnum):
    WARMING_UP = "warming_up"
    BREAKING = "breaking"
    INVESTIGATING = "investigating"
    RESETTING = "resetting"


class DemoPreset(BaseModel):
    """One failure a visitor can pick. The page shows only the symptom until the run ends."""

    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    symptom: str
    service: str
    alert: str
    fault: str = Field(exclude=True)
    params: dict[str, float | str] = Field(exclude=True)


PRESETS: Mapping[str, DemoPreset] = MappingProxyType(
    {
        preset.id: preset
        for preset in (
            DemoPreset(
                id="charges-fail",
                title="Charges are failing",
                symptom="Shoppers reach the checkout, but the payments service returns errors.",
                service="payments",
                alert="HighErrorRate",
                fault="bad_config",
                params={"key": "fee_percent", "value": "-5"},
            ),
            DemoPreset(
                id="stock-is-slow",
                title="Stock checks are slow",
                symptom="Every order still works, but the inventory service takes far too long.",
                service="inventory",
                alert="HighLatency",
                fault="slow_query",
                params={"ms": 1500.0},
            ),
            DemoPreset(
                id="orders-time-out",
                title="Orders are timing out",
                symptom="The orders service gives up on requests. Is it really orders at fault?",
                service="orders",
                alert="HighErrorRate",
                fault="dependency_timeout",
                params={"target": "inventory"},
            ),
        )
    }
)

SUMMARIES = {
    "HighErrorRate": "{service} 5xx rate is above 5%",
    "HighLatency": "{service} p95 latency is above 500 ms",
}


class DemoRun(BaseModel):
    """The demo in progress, which every visitor can watch."""

    preset: str
    stage: DemoStage
    run_id: UUID | None = Field(default=None, description="Set once the investigation starts.")


class Posted(BaseModel):
    """What stands on the board: the demo in progress, or why the last one failed."""

    current: DemoRun | None = None
    error: str | None = None


class DemoStatus(BaseModel):
    presets: list[DemoPreset]
    current: DemoRun | None
    daily_limit: int
    own_key: bool = Field(description="Whether a visitor may use their own Groq key.")
    error: str | None = Field(default=None, description="Why the last demo did not start its run.")


class UnknownPresetError(LookupError):
    """No preset has this id."""


class DemoBusyError(Exception):
    """Another demo is running."""


class DemoLimitError(Exception):
    """Today's demos, or this visitor's, are used up."""


class KeyRefusedError(Exception):
    """Groq does not accept the visitor's key, or this server takes none."""


KeyCheck = Callable[[SecretStr], Awaitable[bool]]

RunStarted = Callable[[UUID, UUID, str], Awaitable[None]]
"""Told the owner's account id, the run id and the preset id."""


@dataclass(frozen=True)
class DemoTimings:
    warmup_s: float = 15.0
    """Healthy traffic first, so the metrics show what normal looks like."""

    break_s: float = 45.0
    """Broken traffic before the alert, so there is evidence to find."""

    cooldown_s: float = 75.0
    """Quiet time afterwards: the alert rules look back one minute."""

    poll_s: float = 2.0


class DemoService:
    """Runs one demo at a time in the background.

    The process that accepts a demo plays it. The lock and the limits live in the shared
    idempotency store and the progress on the shared board, so any API process can answer a
    visitor (ADR-0056).
    """

    def __init__(
        self,
        runs: RunService,
        environment: DemoEnvironment,
        board: DemoBoard,
        *,
        daily_limit: int = 20,
        visitor_limit: int = 3,
        own_key_limit: int = 10,
        key_check: KeyCheck | None = None,
        on_started: RunStarted | None = None,
        max_run_s: float = 600.0,
        timings: DemoTimings | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._runs = runs
        self._environment = environment
        self._board = board
        self._daily_limit = daily_limit
        self._visitor_limit = visitor_limit
        self._own_key_limit = own_key_limit
        self._key_check = key_check if runs.own_keys is not None else None
        self._on_started = on_started
        self._max_run_s = max_run_s
        self._timings = timings or DemoTimings()
        self._sleep = sleep
        self._posted = Posted()  # what this process wrote last
        self._task: asyncio.Task[None] | None = None

    async def open(self) -> bool:
        """Whether visitors may use the demo now. One in progress finishes either way."""
        return await self._runs.flags.is_on(Flag.DEMO)

    async def _takes_keys(self) -> bool:
        return self._key_check is not None and await self._runs.flags.is_on(Flag.OWN_KEY)

    async def status(self) -> DemoStatus:
        try:
            text = await self._board.read()
            posted = Posted.model_validate_json(text) if text else Posted()
        except Exception:
            # A visitor polls this. What this process knows is better than an error page.
            logger.warning("could not read the demo board", exc_info=True)
            posted = self._posted
        return await self._status(posted)

    async def _status(self, posted: Posted) -> DemoStatus:
        return DemoStatus(
            presets=list(PRESETS.values()),
            current=posted.current,
            daily_limit=self._daily_limit,
            own_key=await self._takes_keys(),
            error=posted.error,
        )

    @property
    def _lock_s(self) -> float:
        """How long a demo may take at most, the reset included."""
        timings = self._timings
        demo_s = timings.warmup_s + timings.break_s + self._max_run_s + timings.cooldown_s
        return demo_s + FAULT_MARGIN_S

    async def _post(self, current: DemoRun | None, error: str | None = None) -> None:
        """Tell everyone. The demo goes on, and the shop is put back, without the board too."""
        self._posted = Posted(current=current, error=error)
        try:
            await self._board.write(
                self._posted.model_dump_json(), DAY_S if current is None else self._lock_s
            )
        except Exception:
            logger.warning("could not write the demo board", exc_info=True)

    async def start(
        self,
        preset_id: str,
        visitor: str,
        model_key: SecretStr | None = None,
        owner: UUID | None = None,
    ) -> DemoStatus:
        """Start a demo, on the visitor's own Groq key if they gave one. The run goes into the
        history of ``owner``, the account of a signed-in visitor.

        Raises UnknownPresetError, DemoBusyError, DemoLimitError or KeyRefusedError.
        """
        preset = PRESETS.get(preset_id)
        if preset is None:
            raise UnknownPresetError(preset_id)
        token = uuid4().hex
        slots = self._runs.idempotency
        if await slots.remember(LOCK_KEY, token, self._lock_s) is not None:
            raise DemoBusyError
        taken: list[str] = []
        try:
            day = self._runs.clock.now().date().isoformat()
            person = await self._hash(visitor)
            if model_key is None:
                key = f"demo:{day}:visitor:{person}"
                taken.append(await self._take(key, self._visitor_limit, token))
                taken.append(await self._take(f"demo:{day}:all", self._daily_limit, token))
            else:
                # Not given back when the key is refused: this must not be a way to test keys.
                await self._take(f"demo:{day}:own:{person}", self._own_key_limit, token)
                if self._key_check is None or not await self._takes_keys():
                    raise KeyRefusedError
                if not await self._key_check(model_key):
                    raise KeyRefusedError
        except BaseException:
            await self._release([*taken, LOCK_KEY], token)
            raise
        first = DemoRun(preset=preset.id, stage=DemoStage.WARMING_UP)
        self._posted = Posted(current=first)
        # The task first: from here on it holds the lock, even if this request is cancelled.
        self._task = asyncio.create_task(
            self._play(preset, token, taken, model_key, owner), name="live-demo"
        )
        # On the board before the answer: the visitor's next question may go to another process.
        await self._post(first)
        return await self._status(Posted(current=first))

    async def aclose(self) -> None:
        """Stop the demo in progress and put the shop back."""
        if self._task is not None:
            # A task cancelled before its first turn cannot run its cleanup block.
            await asyncio.sleep(0)
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def wait(self) -> None:
        """Until the demo in progress, if any, is over."""
        if self._task is not None:
            await self._task

    async def _hash(self, visitor: str) -> str:
        """Visitors' addresses are never stored, only a hash with a salt that changes daily
        and is the same in every API process (ADR-0049)."""
        return await salted(self._runs.idempotency, "demo", self._runs.clock.now(), visitor)

    async def _take(self, prefix: str, limit: int, token: str) -> str:
        for n in range(limit):
            key = f"{prefix}:{n}"
            if await self._runs.idempotency.remember(key, token, DAY_S) is None:
                return key
        raise DemoLimitError

    async def _release(self, keys: list[str], token: str) -> None:
        for key in keys:
            try:
                await self._runs.idempotency.forget(key, token)
            except Exception:
                # The TTL will release this slot. Still attempt the others and restore the shop.
                logger.exception("could not release a demo slot")

    async def _play(
        self,
        preset: DemoPreset,
        token: str,
        taken: list[str],
        model_key: SecretStr | None,
        owner: UUID | None,
    ) -> None:
        started = False
        error: str | None = None
        cooldown_s = self._timings.cooldown_s
        try:
            async with self._environment.traffic():
                await self._sleep(self._timings.warmup_s)
                await self._stage(preset, DemoStage.BREAKING)
                duration_s = self._timings.break_s + self._max_run_s + FAULT_MARGIN_S
                await self._environment.break_service(
                    preset.service, preset.fault, preset.params, duration_s
                )
                await self._sleep(self._timings.break_s)
                run = (
                    await self._runs.start(
                        self._alert(preset), f"demo:{token}", model_key=model_key
                    )
                ).run
                started = True
                await self._stage(preset, DemoStage.INVESTIGATING, run.id)
                await self._tell(owner, run.id, preset)
                await self._follow(run.id)
        except Exception:
            logger.exception("the live demo %s failed", preset.id)
            if not started:
                error = "The last demo could not start its investigation."
                await self._release(taken, token)
        except asyncio.CancelledError:  # the server is stopping: no time to cool down
            cooldown_s = 0
            raise
        finally:
            await self._reset(preset, token, cooldown_s=cooldown_s, error=error)

    async def _reset(
        self, preset: DemoPreset, token: str, *, cooldown_s: float, error: str | None
    ) -> None:
        run_id = self._posted.current.run_id if self._posted.current else None
        await self._stage(preset, DemoStage.RESETTING, run_id)
        restored = False
        try:
            if run_id is not None and self._runs.own_keys is not None:
                try:
                    await self._runs.own_keys.forget(run_id)
                except Exception:
                    logger.exception("could not remove the demo run key")
            try:
                restored = await self._environment.restore()
                if not restored:
                    restored = await self._environment.restore()
            except Exception:
                logger.exception("could not restore the demo shop")
            if not restored:
                # The lock outlasts the injected fault. Don't mix two incidents.
                error = "Shop reset could not be confirmed. Please try again later."
            elif cooldown_s:
                await self._sleep(cooldown_s)
        finally:
            # Before the lock goes: the next demo, maybe in another process, writes after this.
            await self._post(None, error)
            if restored:
                await self._release([LOCK_KEY], token)

    async def _tell(self, owner: UUID | None, run_id: UUID, preset: DemoPreset) -> None:
        if owner is None or self._on_started is None:
            return
        try:
            await self._on_started(owner, run_id, preset.id)
        except Exception:
            logger.exception("run %s could not be added to its owner's history", run_id)

    async def _follow(self, run_id: UUID) -> None:
        for _ in range(int(self._max_run_s / self._timings.poll_s) + 1):
            try:
                if (await self._runs.get(run_id)).is_terminal:
                    return
            except RunNotFoundError:
                return
            await self._sleep(self._timings.poll_s)

    async def _stage(
        self, preset: DemoPreset, stage: DemoStage, run_id: UUID | None = None
    ) -> None:
        await self._post(DemoRun(preset=preset.id, stage=stage, run_id=run_id))

    def _alert(self, preset: DemoPreset) -> Alert:
        return Alert(
            name=preset.alert,
            service=preset.service,
            severity=Severity.CRITICAL,
            summary=SUMMARIES[preset.alert].format(service=preset.service),
            labels={"alertname": preset.alert, "service": preset.service},
            starts_at=self._runs.clock.now(),
        )
