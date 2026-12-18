"""Application factory: every demo service gets the same health, metrics, logging and faults."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from demo.common.faults import ActiveFault, FaultInjector, FaultSpec
from demo.common.observability import Metrics, configure_logging, trace_id_var

TRACE_HEADER = "X-Trace-Id"
ADMIN_PATHS = frozenset({"/health", "/metrics", "/inject-fault", "/clear-faults"})


@dataclass
class ServiceContext:
    """What a service's route handlers need: config, faults, metrics, logger, downstream calls."""

    name: str
    config: dict[str, str]
    faults: FaultInjector = field(default_factory=FaultInjector)
    timeout_s: float = float(os.getenv("DEMO_DOWNSTREAM_TIMEOUT_S", "2.0"))
    transport: httpx.AsyncBaseTransport | None = None

    def __post_init__(self) -> None:
        self.metrics = Metrics(self.name)
        self.log = configure_logging(self.name, os.getenv("DEMO_LOG_LEVEL", "INFO"))
        self.log.addFilter(lambda _record: not self.faults.logs_quiet())
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        """One pooled HTTP client per service.

        Building an httpx client loads the TLS trust store, which costs about 40 ms of CPU.
        Doing that on every downstream call starved the event loop under load, so the client
        is made once and reused until the app shuts down.
        """
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport)
        return self._client

    async def aclose(self) -> None:
        """Close the pooled client; the next call makes a new one."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def setting(self, key: str) -> str:
        """Read a config value, honouring an injected bad_config override."""
        override = self.faults.config_override()
        if override and override[0] == key:
            return override[1]
        return self.config[key]

    async def query(self, name: str, base_ms: float = 5.0) -> None:
        """Simulate a database query; slow_query faults make it slower."""
        started = time.perf_counter()
        await asyncio.sleep(base_ms / 1000 + self.faults.extra_query_s())
        elapsed = time.perf_counter() - started
        self.metrics.db_latency.labels(self.name, name).observe(elapsed)
        if elapsed > 1.0:
            self.log.warning("slow query", extra={"fields": {"query": name, "ms": elapsed * 1000}})

    async def call(self, target: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Call a downstream service, propagating the trace id and recording failures."""
        headers = {TRACE_HEADER: trace_id_var.get()}
        try:
            if self.faults.dependency_times_out(target):
                await asyncio.sleep(self.timeout_s)
                raise httpx.ReadTimeout(f"timed out calling {target}")
            response = await self.client.request(method, url, headers=headers, **kwargs)
            response.raise_for_status()
            return response
        except httpx.TimeoutException as exc:
            self._dependency_failed(target, "timeout", exc)
            raise HTTPException(504, f"{target} timed out") from exc
        except httpx.HTTPError as exc:
            self._dependency_failed(target, "error", exc)
            raise HTTPException(502, f"{target} failed") from exc

    def _dependency_failed(self, target: str, reason: str, exc: Exception) -> None:
        self.metrics.dependency_errors.labels(self.name, target, reason).inc()
        self.log.error(
            f"call to {target} failed",
            extra={"fields": {"target": target, "reason": reason, "detail": str(exc)}},
        )


Handler = Callable[[Request], Awaitable[Response]]


def create_app(ctx: ServiceContext) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await ctx.aclose()

    app = FastAPI(title=f"demo-{ctx.name}", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.ctx = ctx

    @app.middleware("http")
    async def observe(request: Request, call_next: Handler) -> Response:
        trace_id_var.set(request.headers.get(TRACE_HEADER) or uuid.uuid4().hex)
        route = request.url.path
        if route in ADMIN_PATHS:
            return await call_next(request)
        started = time.perf_counter()
        await asyncio.sleep(ctx.faults.extra_latency_s())
        ctx.faults.leak_memory()
        if ctx.faults.should_fail():
            response: Response = JSONResponse({"detail": "internal error"}, status_code=500)
            ctx.log.error("unhandled error", extra={"fields": {"route": route}})
        else:
            try:
                response = await call_next(request)
            except Exception:
                ctx.log.exception("unhandled error", extra={"fields": {"route": route}})
                response = JSONResponse({"detail": "internal error"}, status_code=500)
        elapsed = time.perf_counter() - started
        status = str(response.status_code)
        labels = (ctx.name, request.method, route)
        ctx.metrics.requests.labels(*labels, status).inc()
        ctx.metrics.latency.labels(*labels).observe(elapsed)
        if response.status_code >= 500:
            ctx.metrics.errors.labels(*labels, status).inc()
        ctx.log.info(
            "request",
            extra={
                "fields": {
                    "method": request.method,
                    "route": route,
                    "status": response.status_code,
                    "duration_ms": round(elapsed * 1000, 2),
                }
            },
        )
        noise = ctx.faults.noise_message()
        if noise is not None:
            ctx.log.error(noise, extra={"fields": {"route": route}})
        response.headers[TRACE_HEADER] = trace_id_var.get()
        return response

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": ctx.name}

    @app.get("/metrics")
    async def metrics() -> Response:
        body = b"" if ctx.faults.metrics_quiet() else generate_latest(ctx.metrics.registry)
        return Response(body, media_type=CONTENT_TYPE_LATEST)

    @app.post("/inject-fault")
    async def inject_fault(spec: FaultSpec) -> ActiveFault:
        return ctx.faults.inject(spec)

    @app.post("/clear-faults")
    async def clear_faults() -> dict[str, str]:
        ctx.faults.clear()
        return {"status": "cleared"}

    return app
