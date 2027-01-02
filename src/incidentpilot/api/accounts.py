"""AccountService: sign-up, sessions and run history (ADR-0038)."""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Collection
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, SecretStr

from incidentpilot.api.demo import PRESETS
from incidentpilot.api.report import build_report
from incidentpilot.api.salt import salted
from incidentpilot.api.service import RunService
from incidentpilot.domain.accounts import Account, Device, StartedRun, device_name
from incidentpilot.domain.flags import Flag
from incidentpilot.domain.paging import Mark
from incidentpilot.domain.ports.account_store import AccountStore
from incidentpilot.domain.ports.identity import IdentityProvider, TooManyAttemptsError
from incidentpilot.domain.run import RunStatus

SESSION_LIFE = timedelta(days=14)
WINDOW_S = 15 * 60
HISTORY = 30
"""Runs on one page of the history."""


class SignUpPausedError(Exception):
    """New accounts are switched off for now (ADR-0060)."""


class TwoFactorOffError(Exception):
    """This server does not offer a second factor (ADR-0061)."""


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

    async def _count(self, kind: str, who: str) -> None:
        """Count one attempt in this quarter of an hour; raise once there are too many."""
        hashed = await salted(self._runs.idempotency, "auth", self._runs.clock.now(), who)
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
        if not await self._runs.flags.is_on(Flag.SIGN_UP):
            raise SignUpPausedError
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

    async def sign_in(
        self,
        visitor: str,
        email: str,
        password: SecretStr,
        code: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[Account, str]:
        """The account and a new session token. Only the token's hash is stored."""
        await self._attempt(visitor, email)
        account = await self._identity.sign_in(email, password, code)
        token = secrets.token_urlsafe(32)
        now = self._runs.clock.now()
        await self._store.open_session(
            account,
            _hash(token),
            opened_at=now,
            expires_at=now + SESSION_LIFE,
            device=device_name(user_agent),
        )
        # With what only we know about the account, such as its plan.
        return await self._store.session_account(_hash(token), now) or account, token

    async def account(self, token: str | None) -> Account | None:
        if not token:
            return None
        return await self._store.session_account(_hash(token), self._runs.clock.now())

    async def sign_out(self, token: str | None) -> None:
        if token:
            await self._store.close_session(_hash(token))

    async def devices(self, account: Account, token: str | None) -> list[Device]:
        """Where the person is signed in (ADR-0068)."""
        return await self._store.devices(account.id, _hash(token or ""), self._runs.clock.now())

    async def sign_out_device(self, account: Account, device_id: UUID) -> bool:
        return await self._store.close_device(account.id, device_id)

    async def sign_out_others(self, account: Account, token: str | None) -> None:
        """Everywhere but here."""
        await self._store.close_other_sessions(account.id, _hash(token or ""))

    async def add_run(self, account_id: UUID, run_id: UUID, preset: str) -> None:
        started = StartedRun(run_id=run_id, preset=preset, started_at=self._runs.clock.now())
        await self._store.add_run(account_id, started)

    async def history(
        self,
        account: Account,
        limit: int = HISTORY,
        before: Mark | None = None,
        preset: str | None = None,
    ) -> tuple[list[HistoryEntry], Mark | None]:
        """One page of the person's runs, newest first, and where the next one starts. With
        ``preset``, only the runs of that failure."""
        page = await self._store.runs(account.id, limit + 1, before, preset)
        more, page = len(page) > limit, page[:limit]
        runs = {run.id: run for run in await self._runs.store.load_runs([s.run_id for s in page])}
        entries: list[HistoryEntry] = []
        for started in page:
            run = runs.get(started.run_id)
            if run is None:
                continue
            report = build_report(run)
            cause, alert = report.root_cause, report.alert
            broken = PRESETS.get(started.preset)
            entries.append(
                HistoryEntry(
                    run_id=run.id,
                    preset=started.preset,
                    title=broken.title if broken else alert.name if alert else started.preset,
                    started_at=started.started_at,
                    status=run.status,
                    finding=cause.claim if cause else None,
                    service=cause.service if cause else None,
                    seconds=run.usage.wall_s,
                )
            )
        last = page[-1] if more else None
        return entries, Mark(last.started_at, last.run_id) if last is not None else None

    async def owns(self, token: str | None, run_id: UUID) -> bool:
        """Whether the run was started by the person this session belongs to (ADR-0071)."""
        account = await self.account(token)
        return account is not None and await self._store.has_run(account.id, run_id)

    async def remove_runs(self, account: Account, run_ids: Collection[UUID]) -> bool:
        """Take runs off the person's history. Their reports stay readable by their links."""
        return await self._store.hide_runs(account.id, run_ids, self._runs.clock.now())

    async def restore_runs(self, account: Account, run_ids: Collection[UUID]) -> bool:
        """Undo ``remove_runs``."""
        return await self._store.hide_runs(account.id, run_ids, None)

    async def offers_two_factor(self) -> bool:
        return await self._runs.flags.is_on(Flag.TWO_FACTOR)

    async def begin_two_factor(self, visitor: str, account: Account, password: SecretStr) -> str:
        """The key to put in an authenticator app. It asks for nothing yet (ADR-0061)."""
        if not await self.offers_two_factor():
            raise TwoFactorOffError
        await self._attempt(visitor, account.email)
        return await self._identity.begin_two_factor(account.email, password)

    async def finish_two_factor(
        self, visitor: str, account: Account, password: SecretStr, code: str
    ) -> None:
        await self._attempt(visitor, account.email)
        await self._identity.finish_two_factor(account.email, password, code)
        await self._store.set_two_factor(account.id, True)

    async def stop_two_factor(
        self, visitor: str, account: Account, password: SecretStr, code: str
    ) -> None:
        await self._attempt(visitor, account.email)
        await self._identity.stop_two_factor(account.email, password, code)
        await self._store.set_two_factor(account.id, False)

    async def delete(
        self, visitor: str, account: Account, password: SecretStr, code: str | None = None
    ) -> None:
        """Delete the person here and at the identity provider. The password must be right, and
        so must the code of someone who uses two factors."""
        await self._attempt(visitor, account.email)
        await self._identity.delete(account.email, password, code)
        await self._store.delete(account.id)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
