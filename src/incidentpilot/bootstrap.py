"""Composition root: the only module that picks concrete adapters for ports."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from redis.asyncio import Redis

from incidentpilot.adapters.clock import SystemClock
from incidentpilot.adapters.events import LoggingEventSink
from incidentpilot.adapters.groq import DEFAULT_CATALOG, GroqLLMClient
from incidentpilot.adapters.memory import InMemoryIncidentRepository
from incidentpilot.adapters.postgres import PostgresStateStore, create_engine, migrate
from incidentpilot.adapters.redis_queue import RedisRunQueue
from incidentpilot.config import Settings
from incidentpilot.domain.ports.event_sink import EventSink
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.services import IncidentService
from incidentpilot.orchestrator import DagScheduler, StepHandler, Worker


@dataclass(frozen=True)
class Container:
    """Everything the entry points need, already wired."""

    settings: Settings
    incidents: IncidentService


def build_container(settings: Settings | None = None) -> Container:
    """Wire adapters to ports. Swap adapters here, nowhere else."""
    resolved = settings or Settings()
    incidents = IncidentService(repository=InMemoryIncidentRepository(), clock=SystemClock())
    return Container(settings=resolved, incidents=incidents)


@asynccontextmanager
async def worker_runtime(
    handlers: Mapping[str, StepHandler],
    settings: Settings | None = None,
    *,
    events: EventSink | None = None,
    concurrency: int = 4,
) -> AsyncIterator[Worker]:
    """A Worker on Postgres (checkpoints) and Redis (queue), with migrations applied.

    Closes the database pool and Redis connection on exit.
    """
    resolved = settings or Settings()
    if resolved.database_url is None:
        msg = "INCIDENTPILOT_DATABASE_URL is not set"
        raise RuntimeError(msg)
    engine = create_engine(resolved.database_url.get_secret_value())
    redis = Redis.from_url(resolved.redis_url.get_secret_value())
    try:
        await migrate(engine)
        store = PostgresStateStore(engine)
        scheduler = DagScheduler(
            handlers, store, events or LoggingEventSink(), SystemClock(), concurrency=concurrency
        )
        yield Worker(RedisRunQueue(redis), store, scheduler, lease_ttl_s=resolved.lease_ttl_s)
    finally:
        await redis.aclose()
        await engine.dispose()


@asynccontextmanager
async def llm_client(settings: Settings | None = None) -> AsyncIterator[LLMClient]:
    """The Groq LLMClient with the default routes, sharing one HTTP connection pool.

    Agents wrap it per step with ``BudgetedLLMClient(llm, ctx.budget)`` so every call is
    charged to the run. Needs GROQ_API_KEY (kept in the git-ignored .env).
    """
    resolved = settings or Settings()
    if resolved.groq_api_key is None:
        msg = "GROQ_API_KEY is not set; add it to your local .env"
        raise RuntimeError(msg)
    catalog = DEFAULT_CATALOG.with_overrides(
        requests_per_minute=resolved.llm_requests_per_minute,
        tokens_per_minute=resolved.llm_tokens_per_minute,
    )
    async with httpx.AsyncClient(timeout=resolved.llm_timeout_s) as http:
        yield GroqLLMClient(
            http, resolved.groq_api_key, catalog=catalog, base_url=resolved.groq_base_url
        )
