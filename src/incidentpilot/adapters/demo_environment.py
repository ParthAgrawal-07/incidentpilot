"""HttpDemoEnvironment: the demo shop's services over HTTP (demo/README.md)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import AsyncIterator, Sequence

import httpx

logger = logging.getLogger(__name__)

ITEMS = ("widget", "gadget", "gizmo", "doohickey")


class HttpDemoEnvironment:
    """``service_url`` has a ``{service}`` placeholder, e.g. ``http://{service}:8000``."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        service_url: str,
        services: Sequence[str],
        *,
        entry_service: str = "gateway",
        interval_s: float = 0.2,
    ) -> None:
        self._http = http
        self._service_url = service_url
        self._services = tuple(services)
        self._entry = entry_service
        self._interval_s = interval_s

    def _url(self, service: str, path: str) -> str:
        return self._service_url.format(service=service) + path

    @contextlib.asynccontextmanager
    async def traffic(self) -> AsyncIterator[None]:
        task = asyncio.create_task(self._shop(), name="demo-traffic")
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _shop(self) -> None:
        async with asyncio.TaskGroup() as shoppers:
            while True:
                shoppers.create_task(self._checkout())
                await asyncio.sleep(self._interval_s)

    async def _checkout(self) -> None:
        params: dict[str, str | int] = {
            "item": random.choice(ITEMS),  # noqa: S311 - demo traffic, not security
            "qty": random.randint(1, 3),  # noqa: S311
        }
        with contextlib.suppress(httpx.HTTPError):  # a broken shop is the point of the demo
            await self._http.get(self._url(self._entry, "/checkout"), params=params)

    async def break_service(
        self, service: str, fault: str, params: dict[str, float | str], duration_s: float
    ) -> None:
        body = {"type": fault, "params": params, "duration_s": duration_s}
        response = await self._http.post(self._url(service, "/inject-fault"), json=body)
        response.raise_for_status()

    async def restore(self) -> bool:
        async def clear(service: str) -> bool:
            try:
                response = await self._http.post(self._url(service, "/clear-faults"))
                response.raise_for_status()
                return True
            except httpx.HTTPError:
                logger.warning("could not clear the faults on %s", service, exc_info=True)
                return False

        return all(await asyncio.gather(*(clear(service) for service in self._services)))
