"""Change-request port: put an approved fix on a branch for people to review."""

from typing import Protocol

from incidentpilot.domain.fix import ChangeRequest, ChangeRequestInput


class ChangeRequestPort(Protocol):
    """Opens a branch (and a pull request where there is a forge) with an approved fix.

    Only the API's approve route calls it, after a person approved the fix. It never merges.
    Calling it again for the same run returns the same branch and pull request.
    """

    async def open(self, request: ChangeRequestInput) -> ChangeRequest: ...
