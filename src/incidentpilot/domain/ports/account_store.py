"""Account store port: sessions and each person's run history (ADR-0038)."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from incidentpilot.domain.accounts import Account, StartedRun
from incidentpilot.domain.paging import Mark


class AccountStore(Protocol):
    async def open_session(self, account: Account, token_hash: str, expires_at: datetime) -> None:
        """Save the account if it is new, and a session for it. Only the token's hash is kept."""
        ...

    async def session_account(self, token_hash: str, now: datetime) -> Account | None: ...

    async def close_session(self, token_hash: str) -> None: ...

    async def set_two_factor(self, account_id: UUID, on: bool) -> None: ...

    async def close_sessions_of(self, email: str) -> None:
        """Sign the person out everywhere, for example after a password reset."""
        ...

    async def add_run(self, account_id: UUID, run: StartedRun) -> None: ...

    async def runs(
        self, account_id: UUID, limit: int, before: Mark | None = None
    ) -> list[StartedRun]:
        """Newest first, at most ``limit``, all older than ``before``. Hidden runs are left out."""
        ...

    async def hide_run(self, account_id: UUID, run_id: UUID, at: datetime | None) -> bool:
        """Take the run off the person's history, or put it back when ``at`` is None.

        False when the run is not in this person's history, hidden or not.
        """
        ...

    async def delete(self, account_id: UUID) -> None:
        """Delete the account, its sessions, its history and the runs in it."""
        ...
