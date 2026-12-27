"""Flag store port: which feature flags were changed from their default (ADR-0060)."""

from collections.abc import Mapping
from typing import Protocol

from incidentpilot.domain.flags import Flag


class FlagStore(Protocol):
    async def read(self) -> Mapping[Flag, bool]:
        """The flags someone set. A name this release does not know is left out."""
        ...

    async def write(self, flag: Flag, on: bool | None) -> None:
        """Set the flag, or forget it when ``on`` is None, which brings back its default."""
        ...
