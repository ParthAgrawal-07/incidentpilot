"""Account store port: sessions and each person's run history (ADR-0038)."""

from collections.abc import Collection
from datetime import datetime
from typing import Protocol
from uuid import UUID

from incidentpilot.domain.accounts import Account, Device, StartedRun
from incidentpilot.domain.paging import Mark


class AccountStore(Protocol):
    async def open_session(
        self,
        account: Account,
        token_hash: str,
        *,
        opened_at: datetime,
        expires_at: datetime,
        device: str = "",
    ) -> None:
        """Save the account if it is new, and a session for it. Only the token's hash is kept."""
        ...

    async def session_account(self, token_hash: str, now: datetime) -> Account | None:
        """Whose session it is, if it is still open. Notes that it was used."""
        ...

    async def devices(self, account_id: UUID, token_hash: str, now: datetime) -> list[Device]:
        """The person's open sessions, last used first. ``token_hash`` is the current one."""
        ...

    async def close_device(self, account_id: UUID, device_id: UUID) -> bool:
        """Sign one of the person's devices out. False when they have no such session."""
        ...

    async def close_other_sessions(self, account_id: UUID, token_hash: str) -> None:
        """Sign the person out everywhere but here."""
        ...

    async def close_session(self, token_hash: str) -> None: ...

    async def set_two_factor(self, account_id: UUID, on: bool) -> None: ...

    async def close_sessions_of(self, email: str) -> None:
        """Sign the person out everywhere, for example after a password reset."""
        ...

    async def add_run(self, account_id: UUID, run: StartedRun) -> None: ...

    async def runs(
        self, account_id: UUID, limit: int, before: Mark | None = None, preset: str | None = None
    ) -> list[StartedRun]:
        """Newest first, at most ``limit``, all older than ``before``, optionally only one
        preset's. Hidden runs are left out."""
        ...

    async def has_run(self, account_id: UUID, run_id: UUID) -> bool:
        """Whether this person started the run, also when they took it off their history."""
        ...

    async def count_runs(self, account_id: UUID, preset: str, since: datetime) -> int:
        """How many of this kind the person started, hidden ones included."""
        ...

    async def hide_runs(
        self, account_id: UUID, run_ids: Collection[UUID], at: datetime | None
    ) -> bool:
        """Take runs off the person's history, or put them back when ``at`` is None.

        False when none of them is in this person's history, hidden or not.
        """
        ...

    async def delete(self, account_id: UUID) -> None:
        """Delete the account, its sessions, its history and the runs in it."""
        ...
