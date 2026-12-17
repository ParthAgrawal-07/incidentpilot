"""The FastAPI app: routes only. ``bootstrap`` builds the RunService and serves the app."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from importlib.metadata import PackageNotFoundError, version
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import SecretStr, ValidationError

from incidentpilot.api.approvals import (
    ChangeRequestFailedError,
    FixesDisabledError,
    NotWaitingError,
)
from incidentpilot.api.problems import ProblemError, install_problem_handlers, problem_responses
from incidentpilot.api.report import build_report, report_markdown
from incidentpilot.api.schemas import (
    AlertmanagerPayload,
    DecideFix,
    Health,
    Report,
    RunView,
    StartRun,
    WebhookResult,
)
from incidentpilot.api.service import (
    KeyReusedError,
    RequestInProgressError,
    RunNotFoundError,
    RunService,
)
from incidentpilot.api.webhook import SIGNATURE_HEADER, authorized, bearer_matches
from incidentpilot.domain.fix import Decision
from incidentpilot.domain.run import Run

IDEMPOTENCY_KEY = "Idempotency-Key"
MAX_KEY_LENGTH = 255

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


Service = Annotated[RunService, Depends(get_service)]


async def _load(service: RunService, run_id: UUID) -> Run:
    try:
        return await service.get(run_id)
    except RunNotFoundError as exc:
        raise ProblemError(404, "run-not-found", "No such run", str(exc)) from exc


def create_app(
    service: RunService | None = None,
    *,
    webhook_secret: SecretStr | None = None,
    approval_token: SecretStr | None = None,
    lifespan: Lifespan | None = None,
) -> FastAPI:
    """The API. Pass ``service`` directly (tests) or set ``app.state.service`` in ``lifespan``.

    The webhook refuses every request (503) when no ``webhook_secret`` is configured, and the
    approve and reject routes refuse every request when no ``approval_token`` is configured.
    """
    app = FastAPI(
        title="IncidentPilot API",
        version=_version(),
        summary="Start incident investigations and read their evidence-backed reports.",
        lifespan=lifespan,
    )
    app.state.service = service
    install_problem_handlers(app)

    @app.get("/healthz", tags=["health"])
    async def health() -> Health:
        return Health()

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
    ) -> RunView:
        """Plan an investigation of the alert and queue it. Safe to retry with the same key."""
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
        if not started.created:
            response.status_code = status.HTTP_200_OK
            response.headers["Idempotent-Replayed"] = "true"
        return RunView.of(started.run)

    @app.get("/v1/runs/{run_id}", tags=["runs"], responses=problem_responses(404, 422))
    async def get_run(run_id: UUID, svc: Service) -> RunView:
        """The run's status, budget use and the state of every step."""
        return RunView.of(await _load(svc, run_id))

    @app.get("/v1/runs/{run_id}/report", tags=["runs"], responses=problem_responses(404, 422))
    async def get_report(run_id: UUID, svc: Service) -> Report:
        """What the run found, most confident first. ``complete`` is false while it runs."""
        return build_report(await _load(svc, run_id))

    @app.get(
        "/v1/runs/{run_id}/report.md",
        tags=["runs"],
        response_class=PlainTextResponse,
        responses={
            200: {"content": {"text/markdown": {}}, "description": "The report as Markdown"},
            **problem_responses(404, 422),
        },
    )
    async def get_report_markdown(run_id: UUID, svc: Service) -> PlainTextResponse:
        """The same report as Markdown, for a person or a ticket."""
        text = report_markdown(build_report(await _load(svc, run_id)))
        return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")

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
        return WebhookResult(alerts=await svc.from_alertmanager(payload))

    async def decide_fix(
        run_id: UUID,
        body: DecideFix,
        svc: RunService,
        authorization: str | None,
        decision: Decision,
    ) -> RunView:
        if approval_token is None or not approval_token.get_secret_value():
            raise ProblemError(
                503,
                "approvals-disabled",
                "Approvals are not configured",
                "set INCIDENTPILOT_APPROVAL_TOKEN to let people approve or reject fixes",
            )
        if not bearer_matches(authorization, approval_token):
            raise ProblemError(
                401,
                "unauthorized",
                "Missing or wrong approval token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        await _load(svc, run_id)
        try:
            run = await svc.decide(run_id, decision, body.approver, body.comment)
        except NotWaitingError as exc:
            raise ProblemError(
                409, "not-waiting", "The run is not waiting for a decision", str(exc)
            ) from exc
        except FixesDisabledError as exc:
            raise ProblemError(
                503, "fixes-disabled", "Approving fixes is not configured", str(exc)
            ) from exc
        except ChangeRequestFailedError as exc:
            raise ProblemError(
                502, "change-request-failed", "The fix could not be put on a branch", str(exc)
            ) from exc
        return RunView.of(run)

    decide_responses = problem_responses(401, 404, 409, 422, 502, 503)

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
