"""Composition root: the only module that picks concrete adapters for ports."""

import asyncio
import logging
import signal
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from uuid import UUID

import httpx
from fastapi import FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.access_file import load_access
from incidentpilot.adapters.audit import InMemoryAuditLog
from incidentpilot.adapters.cache import InMemoryCache
from incidentpilot.adapters.catalog import load_service_catalog
from incidentpilot.adapters.change_request import GitHubChangeRequest, LocalGitChangeRequest
from incidentpilot.adapters.clock import SystemClock
from incidentpilot.adapters.codebase import RepoCodebase
from incidentpilot.adapters.cognito import CognitoIdentity
from incidentpilot.adapters.demo_board import InMemoryDemoBoard, RedisDemoBoard
from incidentpilot.adapters.demo_environment import HttpDemoEnvironment
from incidentpilot.adapters.error_reports import error_reports
from incidentpilot.adapters.events import FanOutEventSink, LoggingEventSink
from incidentpilot.adapters.fixed_temperature import FixedTemperatureLLM
from incidentpilot.adapters.groq import DEFAULT_CATALOG, GroqLLMClient
from incidentpilot.adapters.groq.key_check import GroqKeyCheck
from incidentpilot.adapters.groq.prompt_guard import GroqPromptGuard
from incidentpilot.adapters.heartbeats import FileHeartbeats, InMemoryHeartbeats, RedisHeartbeats
from incidentpilot.adapters.incident_memory import RetrievalIncidentMemory
from incidentpilot.adapters.json_logs import setup_logging
from incidentpilot.adapters.material_tools import MaterialTools
from incidentpilot.adapters.mcp import McpToolPort, stdio_server
from incidentpilot.adapters.memory import (
    InMemoryIdempotencyStore,
    InMemoryIncidentRepository,
    InMemoryRunEventLog,
    InMemoryRunQueue,
    InMemoryStateStore,
)
from incidentpilot.adapters.notifiers import Notifications, PagerDutyNotifier, SlackNotifier
from incidentpilot.adapters.postgres import (
    PgVectorIndex,
    PostgresStateStore,
    create_engine,
    migrate,
)
from incidentpilot.adapters.postgres.accounts import PostgresAccountStore, change_plan
from incidentpilot.adapters.postgres.audit import PostgresAuditLog
from incidentpilot.adapters.postgres.cleanup import clean_up
from incidentpilot.adapters.postgres.flags import PostgresFlagStore
from incidentpilot.adapters.redis_cache import RedisCache
from incidentpilot.adapters.redis_client import redis_client
from incidentpilot.adapters.redis_event_log import RedisRunEventLog
from incidentpilot.adapters.redis_idempotency import RedisIdempotencyStore
from incidentpilot.adapters.redis_queue import RedisRunQueue
from incidentpilot.adapters.redis_run_keys import RedisRunKeyStore
from incidentpilot.adapters.redis_run_material import RedisRunMaterialStore
from incidentpilot.adapters.request_counter import InMemoryRequestCounter, RedisRequestCounter
from incidentpilot.adapters.sandbox import DockerSandbox
from incidentpilot.adapters.tracing import tracing
from incidentpilot.agents.base import AgentDeps
from incidentpilot.agents.fix import FixAgent
from incidentpilot.agents.guard import ToolResultGuard, default_guard
from incidentpilot.agents.planner import PlanAgent, Planner
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.registry import agent_registry
from incidentpilot.api import RunService, create_app
from incidentpilot.api.accounts import AccountService
from incidentpilot.api.app import EVENTS_WAIT_S
from incidentpilot.api.approvals import FixReview
from incidentpilot.api.demo import DemoService
from incidentpilot.api.flags import FeatureFlags
from incidentpilot.api.incidents import OwnIncidents
from incidentpilot.api.limits import ApiLimits, Group
from incidentpilot.api.service import Probe
from incidentpilot.config import Environment, Optimization, Settings
from incidentpilot.domain.access import Action
from incidentpilot.domain.audit import AuditCheck, AuditEvent, Outcome
from incidentpilot.domain.budget import Budget
from incidentpilot.domain.catalog import ServiceCatalog
from incidentpilot.domain.flags import DEFAULTS, Flag
from incidentpilot.domain.material import Material
from incidentpilot.domain.memory import RESOLVED, alert_of, past_incident
from incidentpilot.domain.plans import Plan
from incidentpilot.domain.ports.audit_log import AuditLog
from incidentpilot.domain.ports.cache import Cache
from incidentpilot.domain.ports.change_request import ChangeRequestPort
from incidentpilot.domain.ports.clock import Clock
from incidentpilot.domain.ports.demo_board import DemoBoard
from incidentpilot.domain.ports.event_log import RunEventLog
from incidentpilot.domain.ports.event_sink import EventSink
from incidentpilot.domain.ports.heartbeat import Heartbeats
from incidentpilot.domain.ports.idempotency import IdempotencyStore
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.ports.injection_classifier import InjectionClassifier
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.ports.notifier import Notifier
from incidentpilot.domain.ports.request_counter import RequestCounter
from incidentpilot.domain.ports.run_queue import RunQueue
from incidentpilot.domain.ports.state_store import StateStore
from incidentpilot.domain.ports.tool_port import ToolPort
from incidentpilot.domain.run import Run, RunStatus
from incidentpilot.domain.services import IncidentService
from incidentpilot.mcp_servers.repo_runbook import load_runbooks, section_document
from incidentpilot.orchestrator import DagScheduler, StepHandler, Worker
from incidentpilot.orchestrator.caching import CachingLLMClient, CachingTools
from incidentpilot.orchestrator.own_key import OwnKeyHandlers
from incidentpilot.orchestrator.tracing import TracedLLMClient, TracedTools
from incidentpilot.retrieval import (
    DocumentIndex,
    HashingEmbedder,
    HybridRetriever,
    InMemoryIndex,
    LexicalReranker,
)

logger = logging.getLogger(__name__)

TOOL_SERVERS = (
    "incidentpilot.mcp_servers.observability",
    "incidentpilot.mcp_servers.repo_runbook",
)
"""MCP servers the agents use, started as child processes (stdio)."""


@dataclass(frozen=True)
class Container:
    """Everything the entry points need, already wired."""

    settings: Settings
    incidents: IncidentService


def logs(process: str, settings: Settings | None = None) -> None:
    """Set up this process's log lines (ADR-0053) and error reports (ADR-0062); ``process`` is
    api, worker, index or flags."""
    resolved = settings or Settings()
    service = f"incidentpilot-{process}"
    setup_logging(service, level=resolved.log_level, as_json=resolved.json_logs())
    error_reports(resolved.sentry_dsn, service, resolved.environment.value)


def worker_heartbeats(redis: Redis, settings: Settings) -> Heartbeats:
    beats = RedisHeartbeats(redis)
    path = settings.worker_alive_file
    return beats if path is None else FileHeartbeats(path, beats)


def build_container(settings: Settings | None = None) -> Container:
    """Wire adapters to ports. Swap adapters here, nowhere else."""
    resolved = settings or Settings()
    incidents = IncidentService(repository=InMemoryIncidentRepository(), clock=SystemClock())
    return Container(settings=resolved, incidents=incidents)


def retriever(index: DocumentIndex) -> HybridRetriever:
    """Hybrid retrieval over an index with the default embedder and reranker (ADR-0019)."""
    return HybridRetriever(index, HashingEmbedder(), LexicalReranker())


def incident_memory(engine: AsyncEngine | None, settings: Settings) -> IncidentMemory | None:
    """Incident memory on Postgres (with an engine) or in this process (without), or None."""
    if not settings.incident_memory_enabled:
        return None
    index: DocumentIndex = InMemoryIndex() if engine is None else PgVectorIndex(engine)
    return RetrievalIncidentMemory(retriever(index), min_score=settings.incident_memory_min_score)


def memory_engine(settings: Settings) -> AsyncEngine | None:
    """A small pool for the planner's look at past incidents, or None without a database."""
    if settings.database_url is None or not settings.incident_memory_enabled:
        return None
    return create_engine(settings.database_url.get_secret_value(), pool_size=2)


async def index_documents(settings: Settings | None = None) -> tuple[int, int]:
    """Index every runbook section and every resolved run into Postgres; return the counts.

    Safe to run again: documents are replaced by id.
    """
    resolved = settings or Settings()
    if resolved.database_url is None:
        msg = "INCIDENTPILOT_DATABASE_URL is not set"
        raise RuntimeError(msg)
    engine = create_engine(resolved.database_url.get_secret_value(), query_timeout_s=None)
    try:
        await migrate(engine)
        search = retriever(PgVectorIndex(engine))
        sections = load_runbooks(resolved.runbooks_dir)
        await search.add([section_document(s) for s in sections])
        runs = await PostgresStateStore(engine).runs_with_status(*RESOLVED)
        incidents = [i for i in map(past_incident, runs) if i is not None]
        memory = RetrievalIncidentMemory(search)
        for incident in incidents:
            await memory.remember(incident)
        return len(sections), len(incidents)
    finally:
        await engine.dispose()


async def feature_flags(
    change: tuple[Flag, bool | None] | None = None, settings: Settings | None = None
) -> dict[Flag, tuple[bool, bool]]:
    """Every flag as (on, set by someone), after an optional change, which the audit log keeps."""
    resolved = settings or Settings()
    if resolved.database_url is None:
        msg = "INCIDENTPILOT_DATABASE_URL is not set, so there are no flags to change"
        raise RuntimeError(msg)
    engine = create_engine(resolved.database_url.get_secret_value(), pool_size=1)
    try:
        store = PostgresFlagStore(engine)
        if change is not None:
            flag, on = change
            await store.write(flag, on)
            await PostgresAuditLog(engine).record(
                AuditEvent(
                    at=SystemClock().now(),
                    actor="command line",
                    action="flags:change",
                    target=f"flag:{flag}",
                    outcome=Outcome.ALLOWED,
                    detail={True: "on", False: "off", None: "default"}[on],
                )
            )
        held = await store.read()
        return {flag: (held.get(flag, on), flag in held) for flag, on in DEFAULTS.items()}
    finally:
        await engine.dispose()


async def account_plan(
    email: str, plan: Plan | None = None, settings: Settings | None = None
) -> Plan | None:
    """The plan of the account with this address, after an optional change, which the audit log
    keeps without the address (ADR-0073). None when there is no such account."""
    resolved = settings or Settings()
    if resolved.database_url is None:
        msg = "INCIDENTPILOT_DATABASE_URL is not set, so there are no accounts"
        raise RuntimeError(msg)
    engine = create_engine(resolved.database_url.get_secret_value(), pool_size=1)
    try:
        account = await change_plan(engine, email, plan)
        if account is not None and plan is not None:
            await PostgresAuditLog(engine).record(
                AuditEvent(
                    at=SystemClock().now(),
                    actor="command line",
                    action="plans:change",
                    target=f"account:{account.id}",
                    outcome=Outcome.ALLOWED,
                    detail=plan.value,
                )
            )
        return None if account is None else account.plan
    finally:
        await engine.dispose()


async def failed_runs(again: UUID | None = None, settings: Settings | None = None) -> list[Run]:
    """The newest failed runs (ADR-0065). With ``again``, start that one's alert as a new run and
    return only the new run. Asking twice within a day starts it once."""
    resolved = settings or Settings()
    if resolved.database_url is None:
        msg = "INCIDENTPILOT_DATABASE_URL is not set, so no failed runs are kept"
        raise RuntimeError(msg)
    engine = create_engine(resolved.database_url.get_secret_value(), pool_size=1)
    redis = redis_client(resolved.redis_url.get_secret_value())
    try:
        store = PostgresStateStore(engine)
        if again is None:
            return await store.newest(RunStatus.FAILED, limit=20)
        run = await store.load_run(again)
        alert = alert_of(run) if run is not None and run.status is RunStatus.FAILED else None
        if run is None or alert is None:
            msg = f"{again} is not a failed run"
            raise LookupError(msg)
        if run.private:
            msg = f"{again} is private: only the person who started it can start it again"
            raise LookupError(msg)
        runs = RunService(store, RedisRunQueue(redis), RedisIdempotencyStore(redis), SystemClock())
        started = await runs.start(alert, f"again:{run.id}", run.budget)
        if started.created:
            await PostgresAuditLog(engine).record(
                AuditEvent(
                    at=SystemClock().now(),
                    actor="command line",
                    action=Action.START_RUNS,
                    target=f"run:{started.run.id}",
                    outcome=Outcome.ALLOWED,
                    detail=f"again, after run:{run.id} failed",
                )
            )
        return [started.run]
    finally:
        await redis.aclose()
        await engine.dispose()


@asynccontextmanager
async def worker_runtime(
    handlers: Mapping[str, StepHandler],
    settings: Settings | None = None,
    *,
    events: EventSink | None = None,
    concurrency: int = 4,
    forget: Callable[[UUID], Awaitable[None]] | None = None,
) -> AsyncIterator[Worker]:
    """A Worker on Postgres (checkpoints) and Redis (queue), with migrations applied.

    Closes the database pool and Redis connection on exit.
    """
    resolved = settings or Settings()
    if resolved.database_url is None:
        msg = "INCIDENTPILOT_DATABASE_URL is not set"
        raise RuntimeError(msg)
    engine = create_engine(resolved.database_url.get_secret_value())
    redis = redis_client(resolved.redis_url.get_secret_value())
    try:
        await migrate(engine)
        store = PostgresStateStore(engine)
        scheduler = DagScheduler(
            handlers, store, events or LoggingEventSink(), SystemClock(), concurrency=concurrency
        )

        async def upkeep() -> None:
            await clean_up(engine, SystemClock().now(), keep_runs_days=resolved.keep_runs_days)

        async with notifier(resolved) as notify:
            yield Worker(
                RedisRunQueue(redis),
                store,
                scheduler,
                lease_ttl_s=resolved.lease_ttl_s,
                memory=incident_memory(engine, resolved),
                notifier=notify,
                public_url=resolved.public_url,
                heartbeats=worker_heartbeats(redis, resolved),
                upkeep=upkeep,
                forget=forget,
            )
    finally:
        await redis.aclose()
        await engine.dispose()


async def ping_postgres(engine: AsyncEngine) -> None:
    """One round trip to the database, for ``GET /readyz``."""
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


def notifications(settings: Settings, http: httpx.AsyncClient) -> Notifications | None:
    """Slack and PagerDuty, each only when its secret is set (ADR-0047)."""
    found: list[Notifier] = []
    if settings.slack_webhook_url is not None:
        found.append(SlackNotifier(http, settings.slack_webhook_url))
    if settings.pagerduty_routing_key is not None:
        found.append(
            PagerDutyNotifier(
                http,
                settings.pagerduty_routing_key,
                min_severity=settings.pagerduty_min_severity,
            )
        )
    return Notifications(found, timeout_s=settings.notify_timeout_s) if found else None


@asynccontextmanager
async def notifier(settings: Settings) -> AsyncIterator[Notifier | None]:
    """The configured notifiers with their own HTTP client, or None when none is set."""
    if settings.slack_webhook_url is None and settings.pagerduty_routing_key is None:
        yield None
        return
    async with httpx.AsyncClient(timeout=settings.notify_timeout_s) as http:
        yield notifications(settings, http)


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
    async with httpx.AsyncClient(timeout=resolved.llm_timeout_s) as http:
        yield groq_client(http, resolved.groq_api_key, resolved)


def groq_client(http: httpx.AsyncClient, key: SecretStr, settings: Settings) -> LLMClient:
    """A client for one key, with its own client-side rate limits."""
    catalog = DEFAULT_CATALOG.with_overrides(
        requests_per_minute=settings.llm_requests_per_minute,
        tokens_per_minute=settings.llm_tokens_per_minute,
    )
    client: LLMClient = GroqLLMClient(http, key, catalog=catalog, base_url=settings.groq_base_url)
    if settings.llm_temperature is not None:
        client = FixedTemperatureLLM(client, settings.llm_temperature)
    return client


def run_keys(settings: Settings, redis: Redis) -> RedisRunKeyStore | None:
    """Where visitors' own keys are kept (ADR-0037), encrypted with the shared webhook secret."""
    if settings.webhook_secret is None or not settings.webhook_secret.get_secret_value():
        return None
    return RedisRunKeyStore(redis, settings.webhook_secret)


def run_material(settings: Settings, redis: Redis) -> RedisRunMaterialStore | None:
    """Where the logs and metrics of people's own incidents are kept (ADR-0072), like the keys."""
    if settings.webhook_secret is None or not settings.webhook_secret.get_secret_value():
        return None
    return RedisRunMaterialStore(redis, settings.webhook_secret)


def default_budget(settings: Settings) -> Budget:
    """The budget of a run that asks for none.

    Beyond the plan's steps: planning, the critic, its three follow-ups and its recheck, and a
    fix.
    """
    return Budget(
        max_tokens=settings.run_max_tokens,
        max_cost_usd=settings.run_max_cost_usd,
        max_steps=settings.plan_max_steps + 7,
        max_wall_s=settings.run_max_wall_s,
    )


@asynccontextmanager
async def injection_classifier(
    settings: Settings | None = None,
) -> AsyncIterator[InjectionClassifier | None]:
    """Llama Prompt Guard 2 on Groq when INCIDENTPILOT_PROMPT_GUARD_ENABLED is set, else None
    (the guardrails then use their pattern checks only)."""
    resolved = settings or Settings()
    if not resolved.prompt_guard_enabled:
        yield None
        return
    if resolved.groq_api_key is None:
        msg = "INCIDENTPILOT_PROMPT_GUARD_ENABLED needs GROQ_API_KEY in your local .env"
        raise RuntimeError(msg)
    async with httpx.AsyncClient(timeout=resolved.llm_timeout_s) as http:
        yield GroqPromptGuard(
            http,
            resolved.groq_api_key,
            model=resolved.prompt_guard_model,
            base_url=resolved.groq_base_url,
        )


def tool_guard(
    settings: Settings | None = None, classifier: InjectionClassifier | None = None
) -> ToolResultGuard:
    """The guardrails every tool result passes before an agent keeps it (ADR-0018)."""
    resolved = settings or Settings()
    return default_guard(
        classifier,
        max_chars=resolved.guard_max_chars,
        threshold=resolved.prompt_guard_threshold,
        fail_closed=resolved.prompt_guard_fail_closed,
    )


def investigator_handlers(
    tools: ToolPort,
    llm: LLMClient,
    events: EventSink,
    clock: Clock,
    settings: Settings | None = None,
    classifier: InjectionClassifier | None = None,
    cache: Cache | None = None,
) -> Mapping[str, StepHandler]:
    """The logs, metrics and code agents, the critic and (when enabled) the fix agent.

    Every tool result they receive passes the guardrails first (``tool_guard``). Every tool
    and LLM call is traced (``orchestrator.tracing``).
    """
    resolved = settings or Settings()
    deps = AgentDeps(
        tools=TracedTools(cached_tools(tools, resolved, cache)),
        llm=TracedLLMClient(cached_llm(llm, resolved, cache)),
        prompts=PromptRegistry(),
        events=events,
        clock=clock,
        guard=tool_guard(resolved, classifier),
        max_evidence=resolved.max_evidence,
        max_evidence_chars=resolved.max_evidence_chars,
        log_templates=resolved.optimized(Optimization.LOG_TEMPLATES),
    )
    fix: FixAgent | None = None
    if settings is not None and settings.fix_enabled:
        sandbox = DockerSandbox(image=settings.sandbox_image, socket_path=settings.docker_socket)
        fix = FixAgent(deps, RepoCodebase(settings.repo_root), sandbox)
    return agent_registry(deps, fix).handlers()


def material_handlers(
    material: Material,
    llm: LLMClient,
    events: EventSink,
    clock: Clock,
    settings: Settings,
    classifier: InjectionClassifier | None = None,
) -> Mapping[str, StepHandler]:
    """The agents for one person's own incident (ADR-0072). They read nothing but the material:
    no cache, which every run shares, no past incidents, which are other people's, and no fix
    agent, which works on our repository."""
    own = settings.model_copy(update={"fix_enabled": False})
    tools = MaterialTools(material)
    return {
        PlanAgent.action: plan_agent(llm, own, None, None, material.catalog()),
        **investigator_handlers(tools, llm, events, clock, own, classifier, None),
    }


def plan_agent(
    llm: LLMClient,
    settings: Settings,
    cache: Cache | None,
    memory: IncidentMemory | None,
    catalog: ServiceCatalog | None = None,
) -> PlanAgent:
    """The first step of every run (ADR-0051). Without a ``catalog`` it is the server's."""
    planner = Planner(
        TracedLLMClient(cached_llm(llm, settings, cache)),
        PromptRegistry(),
        max_steps=settings.plan_max_steps,
        template_alerts=settings.template_alerts,
        memory=memory,
        similar_limit=settings.similar_incidents,
        early_exit_confidence=settings.early_exit_threshold(),
    )
    return PlanAgent(planner, catalog or load_service_catalog(settings.catalog_path))


def run_cache(settings: Settings, redis: Redis | None = None) -> Cache | None:
    """The cache behind the ``cache`` optimization (ADR-0034), or None in v1. In Redis when
    given one, so the API and every worker share entries and counters; else in this process."""
    if not settings.optimized(Optimization.CACHE):
        return None
    return RedisCache(redis) if redis is not None else InMemoryCache()


LLM_CACHE_NAMESPACE = ",".join(sorted(DEFAULT_CATALOG.models))
"""Every model a route may use: a cached reply is only reused while the models are the same."""


def cached_llm(llm: LLMClient, settings: Settings, cache: Cache | None) -> LLMClient:
    if cache is None:
        return llm
    return CachingLLMClient(llm, cache, settings.llm_cache_ttl_s, LLM_CACHE_NAMESPACE)


def cached_tools(tools: ToolPort, settings: Settings, cache: Cache | None) -> ToolPort:
    if cache is None:
        return tools
    return CachingTools(tools, cache, settings.tool_cache_ttl_s)


def change_requests(settings: Settings, http: httpx.AsyncClient) -> ChangeRequestPort:
    """Where approved fixes go: a draft PR on GitHub when a token and repo are set, else a
    local branch in the checkout."""
    local = LocalGitChangeRequest(settings.repo_root, base=settings.fix_base_branch)
    if settings.github_token is None or settings.github_repo is None:
        return local
    return GitHubChangeRequest(
        local, http, settings.github_token, settings.github_repo, base=settings.fix_base_branch
    )


@asynccontextmanager
async def tool_port(env: Mapping[str, str] | None = None) -> AsyncIterator[ToolPort]:
    """Both MCP tool servers as one ToolPort; their processes stop on exit.

    ``env`` adds environment variables for the servers only, e.g. a runbook search mode.
    """
    servers = [stdio_server(module, env) for module in TOOL_SERVERS]
    async with McpToolPort.connect(servers) as port:
        yield port


@asynccontextmanager
async def api_runtime(
    settings: Settings | None = None,
    *,
    llm: LLMClient | None = None,
    tools: ToolPort | None = None,
) -> AsyncIterator[RunService]:
    """The RunService behind the API.

    With INCIDENTPILOT_DATABASE_URL set, runs are saved in Postgres and queued in Redis for
    separate worker processes (``python -m incidentpilot worker``), which make every model
    call, so the API then needs no model key (ADR-0051). Without it (local mode) everything
    lives in this process: in-memory storage and one worker in the background, so a laptop
    needs no database. ``llm`` and ``tools`` replace the real ones in tests.
    """
    resolved = settings or Settings()
    clock = SystemClock()
    async with AsyncExitStack() as stack:
        store: StateStore
        queue: RunQueue
        idempotency: IdempotencyStore
        memory: IncidentMemory | None
        log: RunEventLog
        keys: RedisRunKeyStore | None = None
        if resolved.database_url is None:
            model = (
                llm if llm is not None else await stack.enter_async_context(llm_client(resolved))
            )
            log = InMemoryRunEventLog(max_events=resolved.event_log_max_events)
            events = FanOutEventSink([LoggingEventSink(), log])
            store, queue = InMemoryStateStore(), InMemoryRunQueue()
            memory = incident_memory(None, resolved)
            audit: AuditLog = InMemoryAuditLog(resolved.audit_max_events)
            beats: Heartbeats = InMemoryHeartbeats()
            probes: dict[str, Probe] = {}
            flags = FeatureFlags()
            idempotency = InMemoryIdempotencyStore()
            cache = run_cache(resolved)
            port = tools if tools is not None else await stack.enter_async_context(tool_port())
            screen = await stack.enter_async_context(injection_classifier(resolved))
            scheduler = DagScheduler(
                {
                    PlanAgent.action: plan_agent(model, resolved, cache, memory),
                    **investigator_handlers(port, model, events, clock, resolved, screen, cache),
                },
                store,
                events,
                clock,
                concurrency=resolved.step_concurrency(),
            )
            worker = Worker(
                queue,
                store,
                scheduler,
                lease_ttl_s=resolved.lease_ttl_s,
                memory=memory,
                notifier=await stack.enter_async_context(notifier(resolved)),
                public_url=resolved.public_url,
                heartbeats=beats,
            )
            stop = asyncio.Event()
            task = asyncio.create_task(worker.run_forever(stop), name="local-worker")
            stack.push_async_callback(_stop_worker, stop, task)
            logger.info("local mode: runs are kept in memory and run in this process")
        else:
            engine = create_engine(resolved.database_url.get_secret_value())
            stack.push_async_callback(engine.dispose)
            redis = redis_client(resolved.redis_url.get_secret_value())
            stack.push_async_callback(redis.aclose)
            await migrate(engine)
            store, queue = PostgresStateStore(engine), RedisRunQueue(redis)
            audit = PostgresAuditLog(engine)
            flags = FeatureFlags(PostgresFlagStore(engine))
            beats = RedisHeartbeats(redis)
            probes = {"postgres": partial(ping_postgres, engine), "redis": redis.ping}
            idempotency = RedisIdempotencyStore(redis)
            keys = run_keys(resolved, redis)
            waiting = redis_client(
                resolved.redis_url.get_secret_value(), blocks_for_s=EVENTS_WAIT_S
            )
            stack.push_async_callback(waiting.aclose)
            log = event_log(waiting, resolved)
            memory = incident_memory(engine, resolved)
            cache = run_cache(resolved, redis)

        fixes: FixReview | None = None
        if resolved.fix_enabled:
            http = await stack.enter_async_context(httpx.AsyncClient(timeout=30.0))
            fixes = FixReview(RepoCodebase(resolved.repo_root), change_requests(resolved, http))
        yield RunService(
            store,
            queue,
            idempotency,
            clock,
            default_budget=default_budget(resolved),
            key_ttl_s=resolved.idempotency_ttl_s,
            fixes=fixes,
            memory=memory,
            events=log,
            cache=cache,
            alerts_start_runs=not resolved.demo_enabled,
            own_keys=keys,
            audit=audit,
            probes=probes,
            heartbeats=beats,
            flags=flags,
            most_waiting=resolved.most_waiting_runs,
        )


@asynccontextmanager
async def limits_runtime(settings: Settings, runs: RunService) -> AsyncIterator[ApiLimits]:
    """Request limits (ADR-0050): counted in Redis with a database, else in this process."""
    per_minute = {
        Group.READ: settings.rate_limit_reads,
        Group.WRITE: settings.rate_limit_writes,
        Group.WEBHOOK: settings.rate_limit_webhook,
    }
    counter: RequestCounter = InMemoryRequestCounter()
    if settings.database_url is None:
        yield ApiLimits(counter, runs.idempotency, runs.clock, per_minute)
        return
    redis = redis_client(settings.redis_url.get_secret_value())
    try:
        counter = RedisRequestCounter(redis)
        yield ApiLimits(counter, runs.idempotency, runs.clock, per_minute)
    finally:
        await redis.aclose()


@asynccontextmanager
async def account_runtime(
    settings: Settings, runs: RunService
) -> AsyncIterator[AccountService | None]:
    """Accounts (ADR-0038), or None without a Cognito app client or a database."""
    if settings.cognito_client_id is None or settings.database_url is None:
        yield None
        return
    engine = create_engine(settings.database_url.get_secret_value(), pool_size=2)
    try:
        async with httpx.AsyncClient(timeout=10.0) as http:
            identity = CognitoIdentity(http, settings.cognito_region, settings.cognito_client_id)
            yield AccountService(identity, PostgresAccountStore(engine), runs)
    finally:
        await engine.dispose()


@asynccontextmanager
async def incidents_runtime(
    settings: Settings, runs: RunService
) -> AsyncIterator[OwnIncidents | None]:
    """People's own incidents (ADR-0072), or None without accounts or a secret to encrypt with.
    The flag ``own_incidents`` decides whether they can be started."""
    if settings.cognito_client_id is None or settings.database_url is None or runs.own_keys is None:
        yield None
        return
    engine = create_engine(settings.database_url.get_secret_value(), pool_size=1)
    redis = redis_client(settings.redis_url.get_secret_value())
    try:
        materials = run_material(settings, redis)
        async with httpx.AsyncClient(timeout=5.0) as http:
            yield (
                None
                if materials is None
                else OwnIncidents(
                    runs,
                    PostgresAccountStore(engine),
                    materials,
                    GroqKeyCheck(http, settings.groq_base_url),
                    per_day=settings.own_incidents_per_day,
                    our_key=settings.paid_plans_on_our_key,
                    free_per_day=settings.free_incidents_per_day if settings.groq_api_key else 0,
                )
            )
    finally:
        await redis.aclose()
        await engine.dispose()


@asynccontextmanager
async def demo_runtime(
    settings: Settings, runs: RunService, accounts: AccountService | None = None
) -> AsyncIterator[DemoService | None]:
    """The public live demo (ADR-0036), or None while it is off."""
    if not settings.demo_enabled:
        yield None
        return
    async with AsyncExitStack() as stack:
        http = await stack.enter_async_context(httpx.AsyncClient(timeout=5.0))
        board: DemoBoard = InMemoryDemoBoard()
        if settings.database_url is not None:
            redis = redis_client(settings.redis_url.get_secret_value())
            stack.push_async_callback(redis.aclose)
            board = RedisDemoBoard(redis)
        services = [s.name for s in load_service_catalog(settings.catalog_path).services]
        demo = DemoService(
            runs,
            HttpDemoEnvironment(http, settings.demo_service_url, services),
            board,
            daily_limit=settings.demo_daily_limit,
            visitor_limit=settings.demo_visitor_limit,
            own_key_limit=settings.demo_own_key_limit,
            key_check=GroqKeyCheck(http, settings.groq_base_url),
            on_started=accounts.add_run if accounts is not None else None,
            max_run_s=settings.run_max_wall_s or 600.0,
        )
        try:
            yield demo
        finally:
            await demo.aclose()


def event_log(redis: Redis, settings: Settings) -> RedisRunEventLog:
    """Where workers write run events and the API reads them (IP-22)."""
    return RedisRunEventLog(
        redis, max_events=settings.event_log_max_events, ttl_s=settings.event_log_ttl_s
    )


async def _stop_worker(stop: asyncio.Event, task: asyncio.Task[int]) -> None:
    stop.set()
    try:
        await asyncio.wait_for(task, timeout=5)
    except TimeoutError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def check_audit_log(settings: Settings | None = None) -> AuditCheck:
    """Whether every sealed event of the audit log is as it was written (ADR-0067)."""
    resolved = settings or Settings()
    if resolved.database_url is not None:
        async with api_runtime(resolved) as runs:
            if isinstance(runs.audit, PostgresAuditLog):
                return await runs.audit.check()
    msg = "INCIDENTPILOT_DATABASE_URL is not set, so no audit log is kept"
    raise RuntimeError(msg)


def create_api(
    settings: Settings | None = None,
    *,
    llm: LLMClient | None = None,
    tools: ToolPort | None = None,
) -> FastAPI:
    """The API app for uvicorn (``--factory``). Builds its RunService at startup."""
    resolved = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with tracing(resolved.otel_endpoint, f"{resolved.otel_service_name}-api"):
            async with (
                api_runtime(resolved, llm=llm, tools=tools) as service,
                account_runtime(resolved, service) as accounts,
                demo_runtime(resolved, service, accounts) as demo,
                incidents_runtime(resolved, service) as incidents,
                limits_runtime(resolved, service) as limits,
            ):
                state = app.state
                state.service, state.demo, state.accounts = service, demo, accounts
                state.limits, state.incidents = limits, incidents
                yield
                state.service = state.demo = state.accounts = state.limits = None
                state.incidents = None

    return create_app(
        webhook_secret=resolved.webhook_secret,
        approval_token=resolved.approval_token,
        lifespan=lifespan,
        access=load_access(resolved.access_file) if resolved.access_file is not None else None,
        open_starts=resolved.environment is not Environment.PRODUCTION,
    )


async def run_worker(settings: Settings | None = None) -> int:
    """Work runs from Postgres and Redis until SIGINT or SIGTERM; return how many finished."""
    resolved = settings or Settings()
    clock = SystemClock()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    with tracing(resolved.otel_endpoint, f"{resolved.otel_service_name}-worker"):
        return await _work(resolved, clock, stop)


async def _work(resolved: Settings, clock: Clock, stop: asyncio.Event) -> int:
    redis = redis_client(resolved.redis_url.get_secret_value())
    try:
        events = FanOutEventSink([LoggingEventSink(), event_log(redis, resolved)])
        return await _work_with(resolved, events, clock, stop)
    finally:
        await redis.aclose()


async def _work_with(
    resolved: Settings, events: EventSink, clock: Clock, stop: asyncio.Event
) -> int:
    async with (
        llm_client(resolved) as llm,
        tool_port() as tools,
        injection_classifier(resolved) as screen,
        httpx.AsyncClient(timeout=resolved.llm_timeout_s) as http,
    ):
        redis = redis_client(resolved.redis_url.get_secret_value())
        cache = run_cache(resolved, redis)
        engine = memory_engine(resolved)
        memory = incident_memory(engine, resolved) if engine is not None else None

        def build(client: LLMClient) -> Mapping[str, StepHandler]:
            return {
                PlanAgent.action: plan_agent(client, resolved, cache, memory),
                **investigator_handlers(tools, client, events, clock, resolved, screen, cache),
            }

        def build_own(
            key: SecretStr | None, material: Material | None
        ) -> Mapping[str, StepHandler]:
            client = llm if key is None else groq_client(http, key, resolved)
            if material is None:
                return build(client)
            return material_handlers(material, client, events, clock, resolved, screen)

        handlers = build(llm)
        keys, materials = run_keys(resolved, redis), run_material(resolved, redis)
        if keys is not None:
            handlers = OwnKeyHandlers(handlers, keys, build_own, materials).handlers()

        async def forget(run_id: UUID) -> None:
            if keys is not None:
                await keys.forget(run_id)
            if materials is not None:
                await materials.forget(run_id)

        try:
            return await _serve(handlers, resolved, events, stop, forget)
        finally:
            await redis.aclose()
            if engine is not None:
                await engine.dispose()


async def _serve(
    handlers: Mapping[str, StepHandler],
    resolved: Settings,
    events: EventSink,
    stop: asyncio.Event,
    forget: Callable[[UUID], Awaitable[None]] | None = None,
) -> int:
    async with worker_runtime(
        handlers, resolved, events=events, concurrency=resolved.step_concurrency(), forget=forget
    ) as worker:
        return await worker.run_forever(stop, drain_s=resolved.worker_drain_s)
