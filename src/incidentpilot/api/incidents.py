"""OwnIncidents: a signed-in person's own incident, investigated from what they give us (ADR-0072).

They bring the logs, metrics and changes, and the model key that pays for reading them. The run is
private (ADR-0071), and what they gave is deleted when it ends.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Annotated, Self
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from incidentpilot.api.schemas import GROQ_KEY
from incidentpilot.api.service import RunService
from incidentpilot.domain.accounts import Account, StartedRun
from incidentpilot.domain.flags import Flag
from incidentpilot.domain.guardrails import redacted
from incidentpilot.domain.material import (
    MAX_CALLS,
    MAX_CHANGES,
    MAX_LOGS,
    MAX_METRICS,
    Material,
    slug,
)
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.ports.account_store import AccountStore
from incidentpilot.domain.ports.run_material import RunMaterialStore
from incidentpilot.domain.run import Run

logger = logging.getLogger(__name__)

OWN = "own"
"""What the history calls these runs, where a demo has its preset."""
DAY_S = 24 * 3600.0
START_S = 30.0
"""How long one start may hold the account's place, if this process dies during it."""
OLDEST = timedelta(days=60)
AHEAD = timedelta(minutes=10)
"""How far a person's clock may run ahead of ours."""

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
KeyCheck = Callable[[SecretStr], Awaitable[bool]]


class IncidentsOffError(Exception):
    """Own incidents are switched off on this server."""


class IncidentRunningError(Exception):
    """This account's last investigation has not ended yet."""


class IncidentLimitError(Exception):
    """This account has started as many as it may today."""


class IncidentKeyRefusedError(Exception):
    """Groq does not accept the key."""


class WrongStartError(ValueError):
    """The incident starts in the future, or too long ago."""


class StartIncident(BaseModel):
    """POST /v1/account/incidents: what happened, and everything there is to read about it."""

    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=100)]
    service: Name = Field(description="The service that is in trouble.")
    started_at: AwareDatetime = Field(description="When the trouble began, with a time zone.")
    summary: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    calls: list[Name] = Field(
        default=[], max_length=MAX_CALLS, description="Services it calls. One may be at fault."
    )
    logs: str = Field(default="", max_length=MAX_LOGS)
    metrics: str = Field(
        default="",
        max_length=MAX_METRICS,
        description="A table: the time in the first column, one metric in each other column.",
    )
    changes: str = Field(
        default="", max_length=MAX_CHANGES, description="`git log`, or one change on each line."
    )
    groq_api_key: SecretStr = Field(
        description="Pays for the investigation. Kept encrypted until it ends, then deleted."
    )

    @field_validator("groq_api_key")
    @classmethod
    def _looks_like_a_key(cls, value: SecretStr) -> SecretStr:
        if not GROQ_KEY.fullmatch(value.get_secret_value()):
            msg = "this does not look like a Groq API key"
            raise ValueError(msg)
        return value

    @field_validator("logs", "metrics", "changes")
    @classmethod
    def _plain_text(cls, value: str) -> str:
        return value.replace("\x00", "")  # Postgres keeps no such character

    @model_validator(mode="after")
    def _something_to_read(self) -> Self:
        if not (self.logs.strip() or self.metrics.strip()):
            msg = "give logs or metrics: there is nothing to read without them"
            raise ValueError(msg)
        return self

    def material(self) -> Material:
        return Material(
            service=slug(self.service),
            calls=tuple(dict.fromkeys(slug(name) for name in self.calls)),
            started_at=self.started_at,
            logs=self.logs,
            metrics=self.metrics,
            changes=self.changes,
        )

    def alert(self) -> Alert:
        """What the planner is told. These words are stored with the run, so keys, passwords and
        e-mail addresses in them are taken out first, as they are in the logs (ADR-0018)."""
        return Alert(
            name=redacted(self.title),
            service=slug(self.service),
            severity=Severity.CRITICAL,
            summary=redacted(self.summary),
            starts_at=self.started_at,
        )


class StartedIncident(BaseModel):
    run_id: UUID


class OwnIncidents:
    """Starts them, one at a time for each account and so many a day."""

    def __init__(
        self,
        runs: RunService,
        accounts: AccountStore,
        materials: RunMaterialStore,
        key_check: KeyCheck,
        *,
        per_day: int = 10,
    ) -> None:
        self._runs = runs
        self._accounts = accounts
        self._materials = materials
        self._key_check = key_check
        self._per_day = per_day

    async def open(self) -> bool:
        return await self._runs.flags.is_on(Flag.OWN_INCIDENTS)

    async def start(self, account: Account, incident: StartIncident) -> Run:
        """Start one. Raises IncidentsOffError, WrongStartError, IncidentRunningError,
        IncidentLimitError, IncidentKeyRefusedError or QueueFullError."""
        if not await self.open():
            raise IncidentsOffError
        now = self._runs.clock.now()
        if not now - OLDEST <= incident.started_at <= now + AHEAD:
            raise WrongStartError
        slots, token = self._runs.idempotency, uuid4().hex
        place = f"incident:starting:{account.id}"
        if await slots.remember(place, token, START_S) is not None:
            raise IncidentRunningError
        try:
            if await self._running(account):
                raise IncidentRunningError
            await self._count(account, token)
            # Counted first and not given back: this must not be a way to test keys.
            if not await self._key_check(incident.groq_api_key):
                raise IncidentKeyRefusedError
            return await self._start(account, incident, token)
        finally:
            await slots.forget(place, token)

    async def _running(self, account: Account) -> bool:
        last = await self._accounts.runs(account.id, 1, preset=OWN)
        runs = await self._runs.store.load_runs([started.run_id for started in last])
        return any(not run.is_terminal for run in runs)

    async def _count(self, account: Account, token: str) -> None:
        day = self._runs.clock.now().date().isoformat()
        for n in range(self._per_day):
            key = f"incident:{day}:{account.id}:{n}"
            if await self._runs.idempotency.remember(key, token, DAY_S) is None:
                return
        raise IncidentLimitError

    async def _start(self, account: Account, incident: StartIncident, token: str) -> Run:
        material = incident.material()

        async def prepare(run_id: UUID) -> None:
            await self._materials.put(run_id, material)
            mine = StartedRun(run_id=run_id, preset=OWN, started_at=self._runs.clock.now())
            await self._accounts.add_run(account.id, mine)

        started = await self._runs.start(
            incident.alert(),
            f"incident:{token}",
            model_key=incident.groq_api_key,
            private=True,
            prepare=prepare,
        )
        return started.run
