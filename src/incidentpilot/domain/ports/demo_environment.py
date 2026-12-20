"""Demo environment port: the services the public live demo breaks on purpose (ADR-0036)."""

from contextlib import AbstractAsyncContextManager
from typing import Protocol


class DemoEnvironment(Protocol):
    """The demo shop: send it shoppers, break one service, put everything back."""

    def traffic(self) -> AbstractAsyncContextManager[None]:
        """Steady shoppers for as long as the context is open."""
        ...

    async def break_service(
        self, service: str, fault: str, params: dict[str, float | str], duration_s: float
    ) -> None:
        """Inject a fault. It ends by itself after ``duration_s``, even if nobody restores."""
        ...

    async def restore(self) -> bool:
        """Attempt every service. Return true only when all confirmed the reset."""
        ...
