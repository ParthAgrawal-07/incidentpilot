"""Demo board port: what every visitor is told about the live demo (ADR-0056)."""

from typing import Protocol


class DemoBoard(Protocol):
    """One text that every API process can read. The process that runs the demo writes it."""

    async def write(self, text: str, ttl_s: float) -> None:
        """Replace the text. It disappears after ``ttl_s``, so a demo whose process died does
        not stay on the board for good."""
        ...

    async def read(self) -> str | None:
        """The last text written, or None when there is none or it ran out."""
        ...
