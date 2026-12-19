"""AccountService: sign-up, sessions and run history (ADR-0038)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, SecretStr

from incidentpilot.api.demo import PRESETS
from incidentpilot.api.report import build_report
from incidentpilot.api.service import RunNotFoundError, RunService
from incidentpilot.domain.accounts import Account, StartedRun
from incidentpilot.domain.ports.account_store import AccountStore
from incidentpilot.domain.ports.identity import IdentityProvider, TooManyAttemptsError
from incidentpilot.domain.run import RunStatus

SESSION_LIFE = timedelta(days=14)
WINDOW_S = 15 * 60
HISTORY = 30
"""Runs shown in the history."""


class HistoryEntry(BaseModel):
    run_id: UUID
    preset: str
    title: str
    started_at: datetime
    status: RunStatus
    finding: str | None = Field(description="The root cause the run named, if any.")
    service: str | None
    seconds: float


class AccountService:
    def __init__(
        self,
        identity: IdentityProvider,
        store: AccountStore,
        runs: RunService,
        *,
        attempts_per_visitor: int = 20,
        attempts_per_email: int = 8,
    ) -> None:
        self._identity = identity
        self._store = store
        self._runs = runs
        self._limits = {"visitor": attempts_per_visitor, "email": attempts_per_email}
        self._salt = secrets.token_bytes(32)

    async def _count(self, kind: str, who: str) -> None:
        """Count one attempt in this quarter of an hour; raise once there are too many."""
        hashed = hmac.new(self._salt, who.encode(), hashlib.sha256).hexdigest()[:32]
        window = int(self._runs.clock.now().timestamp() // WINDOW_S)
        for n in range(self._limits[kind]):
            key = f"auth:{kind}:{window}:{hashed}:{n}"
            if await self._runs.idempotency.remember(key, uuid4().hex, WINDOW_S) is None:
                return
        raise TooManyAttemptsError

    async def _attempt(self, visitor: str, email: str) -> None:
        await self._count("visitor", visitor)
        await self._count("email", email)

    async def sign_up(self, visitor: str, email: str, password: SecretStr) -> None:
        await self._attempt(visitor, email)
        await self._identity.sign_up(email, password)

    async def confirm(self, visitor: str, email: str, code: str) -> None:
        await self._attempt(visitor, email)
        await self._identity.confirm(email, code)

    async def resend_code(self, visitor: str, email: str) -> None:
        await self._attempt(visitor, email)
        await self._identity.resend_code(email)

    async def forgot_password(self, visitor: str, email: str) -> None:
        await self._attempt(visitor, email)
        await self._identity.forgot_password(email)

    async def reset_password(
        self, visitor: str, email: str, code: str, password: SecretStr
    ) -> None:
        await self._attempt(visitor, email)
        await self._identity.reset_password(email, code, password)
        await self._store.close_sessions_of(email)

    async def sign_in(self, visitor: str, email: str, password: SecretStr) -> tuple[Account, str]:
        """The account and a new session token. Only the token's hash is stored."""
        await self._attempt(visitor, email)
        account = await self._identity.sign_in(email, password)
        token = secrets.token_urlsafe(32)
        expires_at = self._runs.clock.now() + SESSION_LIFE
        await self._store.open_session(account, _hash(token), expires_at)
        return account, token

    async def account(self, token: str | None) -> Account | None:
        if not token:
            return None
        return await self._store.session_account(_hash(token), self._runs.clock.now())

    async def sign_out(self, token: str | None) -> None:
        if token:
            await self._store.close_session(_hash(token))

    async def add_run(self, account_id: UUID, run_id: UUID, preset: str) -> None:
        started = StartedRun(run_id=run_id, preset=preset, started_at=self._runs.clock.now())
        await self._store.add_run(account_id, started)

    async def history(self, account: Account) -> list[HistoryEntry]:
        entries: list[HistoryEntry] = []
        for started in await self._store.runs(account.id, HISTORY):
            try:
                run = await self._runs.get(started.run_id)
            except RunNotFoundError:
                continue
            cause = build_report(run).root_cause
            preset = PRESETS.get(started.preset)
            entries.append(
                HistoryEntry(
                    run_id=run.id,
                    preset=started.preset,
                    title=preset.title if preset else started.preset,
                    started_at=started.started_at,
                    status=run.status,
                    finding=cause.claim if cause else None,
                    service=cause.service if cause else None,
                    seconds=run.usage.wall_s,
                )
            )
        return entries

    async def delete(self, visitor: str, account: Account, password: SecretStr) -> None:
        """Delete the person here and at the identity provider. The password must be right."""
        await self._attempt(visitor, account.email)
        await self._identity.delete(account.email, password)
        await self._store.delete(account.id)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
