"""The FastAPI app: routes only. ``bootstrap`` builds the RunService and serves the app."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Header, Query, Request, Response, status
from fastapi.responses import PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import SecretStr, ValidationError

from incidentpilot.api.access import audit, member_for, require
from incidentpilot.api.account_routes import Session, router
from incidentpilot.api.accounts import AccountService
from incidentpilot.api.approvals import (
    ChangeRequestFailedError,
    FixesDisabledError,
    NotWaitingError,
)
from incidentpilot.api.compression import CompressionMiddleware
from incidentpilot.api.deadline import REQUEST_TIMEOUT_S, DeadlineMiddleware
from incidentpilot.api.demo import (
    DemoBusyError,
    DemoLimitError,
    DemoService,
    DemoStatus,
    KeyRefusedError,
    UnknownPresetError,
)
from incidentpilot.api.events import MOST_STREAMS, EventStreamResponse, StreamCount, run_events
from incidentpilot.api.incidents import OwnIncidents
from incidentpilot.api.limits import VISITOR, ApiLimits, RateLimitMiddleware
from incidentpilot.api.paging import Before, link_next
from incidentpilot.api.problems import ProblemError, install_problem_handlers, problem_responses
from incidentpilot.api.report import build_report, report_markdown
from incidentpilot.api.schemas import (
    AlertmanagerPayload,
    DecideFix,
    Health,
    Readiness,
    Report,
    RunView,
    SiteView,
    StartDemo,
    StartRun,
    WebhookResult,
)
from incidentpilot.api.server import until_stopping
from incidentpilot.api.service import (
    KeyReusedError,
    QueueFullError,
    RequestInProgressError,
    RunNotFoundError,
    RunService,
)
from incidentpilot.api.telemetry import TRACING, RequestMetrics, TelemetryMiddleware
from incidentpilot.api.webhook import SIGNATURE_HEADER, authorized, bearer_matches
from incidentpilot.domain.access import AccessList, Action
from incidentpilot.domain.audit import ALERTMANAGER, AuditEvent, Outcome
from incidentpilot.domain.fix import Decision
from incidentpilot.domain.paging import Mark
from incidentpilot.domain.run import Run, RunStatus
from incidentpilot.orchestrator.caching import prometheus_text

logger = logging.getLogger(__name__)
READY_TIMEOUT_S = 2.0
NEVER_KEPT = "private, no-store"
"""Cache-Control of a private run: no cache between the server and its owner may keep it."""

IDEMPOTENCY_KEY = "Idempotency-Key"
MAX_KEY_LENGTH = 255
DEMO_VISITOR = VISITOR
"""Set by the public proxy (Caddyfile) to the visitor's address, for the per-visitor limit."""
EVENTS_WAIT_S = 15.0
"""How long the event stream waits for news before it sends a keep-alive line."""

UI_DIR = Path(__file__).parent / "ui"
UI_FILES = {"app.js": "text/javascript", "app.css": "text/css"}
UI_HEADERS = {
    # Only this API's own script, styles and data; no inline code, no other origin, no frames.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


def _version() -> str:
    try:
        return version("incidentpilot")
    except PackageNotFoundError:  # pragma: no cover - only when run from an uninstalled tree
        return "0.0.0"


def get_service(request: Request) -> RunService:
    service: RunService | None = getattr(request.app.state, "service", None)
    if service is None:
        raise ProblemError(503, "not-ready", "The service is starting", "try again shortly")
    return service


def queue_full() -> ProblemError:
    return ProblemError(
        503,
        "queue-full",
        "Too many investigations are waiting",
        "try again in a minute",
        headers={"Retry-After": "60"},
    )


Service = Annotated[RunService, Depends(get_service)]


async def get_demo(request: Request) -> DemoService:
    demo: DemoService | None = getattr(request.app.state, "demo", None)
    if demo is None:
        raise ProblemError(404, "demo-disabled", "There is no live demo on this server", None)
    if not await demo.open():
        raise ProblemError(503, "demo-paused", "The live demo is switched off for now", None)
    return demo


Demo = Annotated[DemoService, Depends(get_demo)]


def _not_found(run_id: UUID) -> ProblemError:
    return ProblemError(404, "run-not-found", "No such run", str(RunNotFoundError(run_id)))


async def _load(service: RunService, run_id: UUID) -> Run:
    try:
        return await service.get(run_id)
    except RunNotFoundError as exc:
        raise _not_found(run_id) from exc


async def readable_run(
    run_id: UUID, request: Request, response: Response, service: Service, session: Session = None
) -> Run:
    """The run, if this visitor may read it. Anyone with its id may read an ordinary run
    (ADR-0035). A private one is only there for the person who started it; everyone else gets
    the answer for a run that does not exist (ADR-0071)."""
    run = await _load(service, run_id)
    if run.private:
        people: AccountService | None = getattr(request.app.state, "accounts", None)
        if people is None or not await people.owns(session, run_id):
            raise _not_found(run_id)
        response.headers["Cache-Control"] = NEVER_KEPT
    return run


Readable = Annotated[Run, Depends(readable_run)]


def create_app(
    service: RunService | None = None,
    *,
    webhook_secret: SecretStr | None = None,
    approval_token: SecretStr | None = None,
    demo: DemoService | None = None,
    accounts: AccountService | None = None,
    incidents: OwnIncidents | None = None,
    lifespan: Lifespan | None = None,
    access: AccessList | None = None,
    open_starts: bool = True,
    limits: ApiLimits | None = None,
    request_timeout_s: float = REQUEST_TIMEOUT_S,
    most_streams: int = MOST_STREAMS,
) -> FastAPI:
    """The API. Pass ``service`` directly (tests) or set ``app.state.service`` in ``lifespan``.

    The webhook refuses every request (503) when no ``webhook_secret`` is configured, and the
    approve and reject routes refuse every request when no ``approval_token`` is configured.
    With an ``access`` list (ADR-0048), starting runs and deciding fixes need a member's key
    with a role that allows it, the shared approval token is no longer accepted, and the
    audit log can be read by admins. With no list, ``open_starts`` False (production, ADR-0050)
    refuses ``POST /v1/runs`` instead of leaving it open. ``limits`` caps requests per caller,
    and a request that takes over ``request_timeout_s`` is answered with 504 (ADR-0052).
    """
    app = FastAPI(
        title="IncidentPilot API",
        version=_version(),
        summary="Start incident investigations and read their evidence-backed reports.",
        lifespan=lifespan,
        telemetry=TRACING,
    )
    app.state.service = service
    app.state.demo = demo
    app.state.accounts = accounts
    app.state.incidents = incidents
    app.state.limits = limits
    app.state.streams = StreamCount(most_streams)
    app.state.stopping = asyncio.Event()  # set by the server when it stops (ADR-0063)
    app.add_middleware(CompressionMiddleware)
    app.add_middleware(DeadlineMiddleware, timeout_s=request_timeout_s)
    app.add_middleware(RateLimitMiddleware)
    requests = RequestMetrics()
    app.add_middleware(TelemetryMiddleware, metrics=requests)  # added last, so it runs first
    install_problem_handlers(app)
    app.include_router(router)

    @app.get("/healthz", tags=["health"])
    async def health() -> Health:
        return Health()

    @app.get(
        "/readyz",
        tags=["health"],
        responses={503: {"model": Readiness, "description": "A store does not answer"}},
    )
    async def ready(svc: Service, response: Response) -> Readiness:
        """Ready when every store this process needs answers; for load balancers (ADR-0049).

        ``/healthz`` only says the process is up. Workers are listed but do not decide
        readiness: an API with no worker still accepts and queues runs."""
        checks: dict[str, str] = {}
        for name, probe in svc.probes.items():
            try:
                async with asyncio.timeout(READY_TIMEOUT_S):
                    await probe()
                checks[name] = "ok"
            except Exception as exc:
                checks[name] = type(exc).__name__
        workers: list[str] | None = None
        if svc.heartbeats is not None:
            try:
                workers = await svc.heartbeats.alive()
            except Exception as exc:
                checks["heartbeats"] = type(exc).__name__
        ok = all(value == "ok" for value in checks.values())
        if not ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return Readiness(status="ready" if ok else "not_ready", checks=checks, workers=workers)

    @app.get("/metrics", tags=["health"], response_class=PlainTextResponse)
    async def metrics(svc: Service) -> PlainTextResponse:
        """In Prometheus' text format: how long this process's requests took by route
        (ADR-0053), and cache hits and misses (IP-27), zeros while the cache is off."""
        counters = await svc.cache.counters() if svc.cache is not None else {}
        return PlainTextResponse(
            prometheus_text(counters) + requests.text(), media_type="text/plain; version=0.0.4"
        )

    @app.post(
        "/v1/runs",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["runs"],
        responses={
            200: {"model": RunView, "description": "Replay of an earlier request"},
            **problem_responses(400, 409, 422, 503),
        },
    )
    async def start_run(
        body: StartRun,
        response: Response,
        svc: Service,
        idempotency_key: Annotated[
            str | None,
            Header(
                alias=IDEMPOTENCY_KEY,
                description="Unique per request; a retry with the same key returns the same run.",
            ),
        ] = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> RunView:
        """Queue an investigation of the alert and answer at once; a worker plans it first
        (ADR-0051), so new steps appear on the run. Safe to retry with the same key.

        With an access list, needs a key with the responder role or higher. In production it
        always does: without a list nobody can start a run here (alerts still can)."""
        target = f"alert:{body.alert.name}:{body.alert.service}"
        if access is None and not open_starts:
            await audit(svc, Action.START_RUNS, Outcome.DENIED, target=target, detail="no list")
            raise ProblemError(
                503,
                "starting-runs-disabled",
                "Starting runs needs an access list",
                "set INCIDENTPILOT_ACCESS_FILE (docs/deploy.md, Team access)",
            )
        member = await require(svc, access, authorization, Action.START_RUNS, target)
        key = (idempotency_key or "").strip()
        if not key or len(key) > MAX_KEY_LENGTH:
            raise ProblemError(
                400,
                "idempotency-key-required",
                "An Idempotency-Key header is required",
                f"send a unique key of 1 to {MAX_KEY_LENGTH} characters with each new request",
            )
        try:
            started = await svc.start(body.alert, f"run:{key}", body.budget)
        except QueueFullError as exc:
            raise queue_full() from exc
        except KeyReusedError as exc:
            raise ProblemError(
                422, "idempotency-key-reused", "Key used for another request", str(exc)
            ) from exc
        except RequestInProgressError as exc:
            raise ProblemError(
                409,
                "request-in-progress",
                "Request still in progress",
                str(exc),
                headers={"Retry-After": "1"},
            ) from exc
        response.headers["Location"] = f"/v1/runs/{started.run.id}"
        if started.created:
            await audit(
                svc,
                Action.START_RUNS,
                Outcome.ALLOWED,
                member=member,
                target=f"run:{started.run.id}",
                detail=target,
            )
        if not started.created:
            response.status_code = status.HTTP_200_OK
            response.headers["Idempotent-Replayed"] = "true"
        return RunView.of(started.run)

    @app.get("/v1/runs/{run_id}", tags=["runs"], responses=problem_responses(404, 422))
    async def get_run(run: Readable) -> RunView:
        """The run's status, budget use and the state of every step."""
        return RunView.of(run)

    @app.get("/v1/runs/{run_id}/report", tags=["runs"], responses=problem_responses(404, 422))
    async def get_report(run: Readable) -> Report:
        """What the run found, most confident first. ``complete`` is false while it runs."""
        return build_report(run)

    @app.get(
        "/v1/runs/{run_id}/report.md",
        tags=["runs"],
        response_class=PlainTextResponse,
        responses={
            200: {"content": {"text/markdown": {}}, "description": "The report as Markdown"},
            **problem_responses(404, 422),
        },
    )
    async def get_report_markdown(run: Readable) -> PlainTextResponse:
        """The same report as Markdown, for a person or a ticket."""
        text = report_markdown(build_report(run))
        headers = {"Cache-Control": NEVER_KEPT} if run.private else None
        return PlainTextResponse(text, media_type="text/markdown; charset=utf-8", headers=headers)

    @app.get(
        "/v1/runs/{run_id}/events",
        tags=["runs"],
        response_class=StreamingResponse,
        responses={
            200: {
                "content": {"text/event-stream": {}},
                "description": "Server-sent events: every event so far, then new ones live",
            },
            **problem_responses(404, 422, 503),
        },
    )
    async def stream_events(
        run: Readable,
        request: Request,
        svc: Service,
        last_event_id: Annotated[
            str | None,
            Header(alias="Last-Event-ID", description="Resume after this event id."),
        ] = None,
    ) -> StreamingResponse:
        """Follow the run live: step starts and ends, tool calls, retries, the critic, the fix
        and the decision. Each event's name is its ``kind``; the stream ends with ``end`` once
        the run has ended."""
        if svc.events is None:
            raise ProblemError(
                503, "events-disabled", "Run events are not kept on this server", None
            )

        streams: StreamCount = request.app.state.streams

        async def status(rid: UUID) -> RunStatus:
            return (await _load(svc, rid)).status

        stream = run_events(
            svc.events,
            run.id,
            status,
            last_event_id=last_event_id,
            wait_s=EVENTS_WAIT_S,
            disconnected=request.is_disconnected,
        )
        return EventStreamResponse(until_stopping(stream, request.app.state.stopping), streams)

    @app.get("/v1/site", tags=["accounts"])
    async def site(request: Request) -> SiteView:
        """What the public site may offer a visitor who is not signed in (ADR-0072)."""
        incidents: OwnIncidents | None = getattr(request.app.state, "incidents", None)
        if incidents is None or not await incidents.open():
            return SiteView(own_incidents=False, free_first=False)
        return SiteView(own_incidents=True, free_first=incidents.free_per_day > 0)

    @app.get("/v1/demo", tags=["demo"], responses=problem_responses(404, 503))
    async def demo_status(live: Demo) -> DemoStatus:
        """The failures a visitor can pick, and the demo in progress, if any."""
        return await live.status()

    @app.post(
        "/v1/demo/runs",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["demo"],
        responses=problem_responses(404, 409, 422, 429, 503),
    )
    async def start_demo(
        body: StartDemo,
        live: Demo,
        request: Request,
        visitor: Annotated[str | None, Header(alias=DEMO_VISITOR)] = None,
        session: Session = None,
    ) -> DemoStatus:
        """Break the demo shop in one of the fixed ways and investigate it. One at a time."""
        people: AccountService | None = getattr(request.app.state, "accounts", None)
        owner = await people.account(session) if people is not None else None
        try:
            return await live.start(
                body.preset,
                (visitor or "unknown")[:MAX_KEY_LENGTH],
                body.groq_api_key,
                owner.id if owner else None,
            )
        except UnknownPresetError as exc:
            raise ProblemError(404, "unknown-preset", "No such demo", None) from exc
        except KeyRefusedError as exc:
            raise ProblemError(
                422, "key-refused", "Groq did not accept this key", "check it and try again"
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("could not check a visitor's key: %s", type(exc).__name__)
            raise ProblemError(
                503, "key-check-failed", "Groq could not check this key", "try again shortly"
            ) from None
        except DemoBusyError as exc:
            raise ProblemError(
                409, "demo-busy", "A demo is already running", "watch it, or try again in a minute"
            ) from exc
        except DemoLimitError as exc:
            raise ProblemError(
                429,
                "demo-limit",
                "The demo limit for today is reached",
                "the recorded investigations are still open to read",
            ) from exc

    @app.get("/", include_in_schema=False)
    async def home() -> RedirectResponse:
        """The run page links to the site's front page; on the API itself that is the run page."""
        return RedirectResponse("/ui")

    @app.get("/ui", include_in_schema=False)
    async def ui_page() -> Response:
        """The run timeline page (IP-22); ``/ui?run=<id>`` follows one run."""
        body = (UI_DIR / "index.html").read_bytes()
        return Response(body, media_type="text/html; charset=utf-8", headers=UI_HEADERS)

    @app.get("/ui/{name}", include_in_schema=False)
    async def ui_asset(name: str) -> Response:
        media_type = UI_FILES.get(name)
        if media_type is None:
            raise ProblemError(404, "not-found", "No such file", None)
        body = (UI_DIR / name).read_bytes()
        return Response(body, media_type=f"{media_type}; charset=utf-8", headers=UI_HEADERS)

    @app.post(
        "/v1/webhooks/alertmanager",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["webhooks"],
        responses=problem_responses(401, 422, 503),
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": AlertmanagerPayload.model_json_schema()}
                },
            }
        },
    )
    async def alertmanager(
        request: Request,
        svc: Service,
        signature: Annotated[str | None, Header(alias=SIGNATURE_HEADER)] = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> WebhookResult:
        """Start a run for each firing alert. Needs the shared secret (bearer or signature)."""
        if webhook_secret is None or not webhook_secret.get_secret_value():
            raise ProblemError(
                503,
                "webhook-disabled",
                "The webhook is not configured",
                "set INCIDENTPILOT_WEBHOOK_SECRET to enable it",
            )
        body = await request.body()
        if not authorized(body, webhook_secret, signature=signature, authorization=authorization):
            raise ProblemError(
                401,
                "unauthorized",
                "Missing or wrong webhook credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            payload = AlertmanagerPayload.model_validate_json(body)
        except ValidationError as exc:
            raise ProblemError(
                422,
                "invalid-request",
                "The request is not valid",
                f"not an Alertmanager webhook payload: {exc.error_count()} error(s)",
            ) from exc
        try:
            result = WebhookResult(alerts=await svc.from_alertmanager(payload))
        except QueueFullError as exc:
            # Alertmanager sends the group again. Alerts that did start a run do not start another.
            raise queue_full() from exc
        for alert in result.alerts:
            if alert.run_id is not None and not alert.duplicate:
                await audit(
                    svc,
                    Action.START_RUNS,
                    Outcome.ALLOWED,
                    actor=ALERTMANAGER,
                    target=f"run:{alert.run_id}",
                )
        return result

    async def decide_fix(
        run_id: UUID,
        body: DecideFix,
        svc: RunService,
        authorization: str | None,
        decision: Decision,
    ) -> RunView:
        target = f"run:{run_id}"
        action = f"fixes:{'approve' if decision is Decision.APPROVED else 'reject'}"
        if access is not None:
            member = await member_for(svc, access, authorization, Action.DECIDE_FIXES, target)
            approver = member.name
        else:
            member = None
            if approval_token is None or not approval_token.get_secret_value():
                raise ProblemError(
                    503,
                    "approvals-disabled",
                    "Approvals are not configured",
                    "set INCIDENTPILOT_APPROVAL_TOKEN to let people approve or reject fixes",
                )
            if not bearer_matches(authorization, approval_token):
                await audit(svc, action, Outcome.DENIED, target=target, detail="wrong token")
                raise ProblemError(
                    401,
                    "unauthorized",
                    "Missing or wrong approval token",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            if not body.approver:
                raise ProblemError(
                    422, "approver-required", "Say who decides", "send approver with your name"
                )
            approver = body.approver
        await _load(svc, run_id)
        try:
            run = await svc.decide(run_id, decision, approver, body.comment)
        except NotWaitingError as exc:
            raise ProblemError(
                409, "not-waiting", "The run is not waiting for a decision", str(exc)
            ) from exc
        except FixesDisabledError as exc:
            raise ProblemError(
                503, "fixes-disabled", "Approving fixes is not configured", str(exc)
            ) from exc
        except ChangeRequestFailedError as exc:
            await audit(
                svc,
                action,
                Outcome.FAILED,
                member=member,
                actor=approver,
                target=target,
                detail=str(exc),
            )
            raise ProblemError(
                502, "change-request-failed", "The fix could not be put on a branch", str(exc)
            ) from exc
        await audit(
            svc,
            action,
            Outcome.ALLOWED,
            member=member,
            actor=None if member else f"{approver} (shared approval token)",
            target=target,
            detail=body.comment,
        )
        return RunView.of(run)

    decide_responses = problem_responses(401, 403, 404, 409, 422, 502, 503)

    @app.get("/v1/audit", tags=["audit"], responses=problem_responses(401, 403, 422, 503))
    async def read_audit(
        svc: Service,
        request: Request,
        response: Response,
        before: Before = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        actor: Annotated[str | None, Query(max_length=100)] = None,
        action: Annotated[str | None, Query(max_length=50)] = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> list[AuditEvent]:
        """Who started runs and decided fixes, and what was refused, newest first. Admins
        only. The ``Link`` header has the next page."""
        if access is None or svc.audit is None:
            raise ProblemError(
                503,
                "audit-disabled",
                "The audit log cannot be read on this server",
                "set INCIDENTPILOT_ACCESS_FILE with at least one admin",
            )
        member = await member_for(svc, access, authorization, Action.READ_AUDIT, "audit")
        events = await svc.audit.recent(limit + 1, actor=actor, action=action, before=before)
        more, events = len(events) > limit, events[:limit]
        link_next(request, response, Mark(events[-1].at, events[-1].id) if more else None)
        await audit(svc, Action.READ_AUDIT, Outcome.ALLOWED, member=member, target="audit")
        return events

    @app.post("/v1/runs/{run_id}/approve", tags=["fixes"], responses=decide_responses)
    async def approve_fix(
        run_id: UUID,
        body: DecideFix,
        svc: Service,
        authorization: Annotated[str | None, Header()] = None,
    ) -> RunView:
        """Approve the run's tested fix: it goes on a branch (and a draft PR), never merged."""
        return await decide_fix(run_id, body, svc, authorization, Decision.APPROVED)

    @app.post("/v1/runs/{run_id}/reject", tags=["fixes"], responses=decide_responses)
    async def reject_fix(
        run_id: UUID,
        body: DecideFix,
        svc: Service,
        authorization: Annotated[str | None, Header()] = None,
    ) -> RunView:
        """Reject the run's fix. The diagnosis stands; nothing is changed anywhere."""
        return await decide_fix(run_id, body, svc, authorization, Decision.REJECTED)

    return app
