"""RunService: the use cases behind the API. Saves a run and queues it; a worker plans it first."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from uuid import UUID

from pydantic import SecretStr

from incidentpilot.api.approvals import FixReview, decide
from incidentpilot.api.flags import FeatureFlags
from incidentpilot.api.schemas import AlertmanagerAlert, AlertmanagerPayload, AlertOutcome
from incidentpilot.domain.budget import Budget
from incidentpilot.domain.events import FixDecided
from incidentpilot.domain.fix import Decision
from incidentpilot.domain.memory import is_urgent, past_incident
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.plan import planning_graph
from incidentpilot.domain.ports.audit_log import AuditLog
from incidentpilot.domain.ports.cache import Cache
from incidentpilot.domain.ports.clock import Clock
from incidentpilot.domain.ports.event_log import RunEventLog
from incidentpilot.domain.ports.heartbeat import Heartbeats
from incidentpilot.domain.ports.idempotency import IdempotencyStore
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.ports.run_keys import RunKeyStore
from incidentpilot.domain.ports.run_queue import RunQueue
from incidentpilot.domain.ports.state_store import DurableStateStore, StateStore
from incidentpilot.domain.run import Run
from incidentpilot.orchestrator.tracing import run_span

logger = logging.getLogger(__name__)

Probe = Callable[[], Awaitable[object]]
"""Raises when a store this API needs does not answer (ADR-0049)."""


Prepare = Callable[[UUID], Awaitable[None]]
"""Called with a new run's id before the run is saved."""


class RunNotFoundError(LookupError):
    def __init__(self, run_id: UUID) -> None:
        super().__init__(f"no run with id {run_id}")
        self.run_id = run_id


class KeyReusedError(Exception):
    """The idempotency key was used before for a different request."""


class RequestInProgressError(Exception):
    """The idempotency key's first request is still being saved."""


class QueueFullError(Exception):
    """Too many runs wait already; a new one would only wait longer (ADR-0065)."""


@dataclass(frozen=True)
class Started:
    run: Run
    created: bool
    """False when the key had already started this run (a replay)."""


class RunService:
    """Starts runs once per key and reads them back. Workers execute the queued runs."""

    def __init__(
        self,
        store: StateStore,
        queue: RunQueue,
        idempotency: IdempotencyStore,
        clock: Clock,
        *,
        default_budget: Budget | None = None,
        key_ttl_s: float = 24 * 3600,
        fixes: FixReview | None = None,
        events: RunEventLog | None = None,
        memory: IncidentMemory | None = None,
        cache: Cache | None = None,
        alerts_start_runs: bool = True,
        own_keys: RunKeyStore | None = None,
        audit: AuditLog | None = None,
        probes: Mapping[str, Probe] | None = None,
        heartbeats: Heartbeats | None = None,
        flags: FeatureFlags | None = None,
        most_waiting: int = 0,
    ) -> None:
        self.store = store
        self.queue = queue
        self.idempotency = idempotency
        self.clock = clock
        self.default_budget = default_budget or Budget()
        self.key_ttl_s = key_ttl_s
        self.fixes = fixes
        self.events = events
        """Where workers' run events are kept, for ``GET /v1/runs/{id}/events`` (IP-22)."""
        self.memory = memory
        """Where a decided run is remembered; an approved fix marks it human-confirmed."""
        self.cache = cache
        """The cache optimization's store, whose counters ``GET /metrics`` exports (IP-27)."""
        self.own_keys = own_keys
        """Where the API keys of runs that bring their own are kept (ADR-0037)."""
        self.audit = audit
        self.probes: Mapping[str, Probe] = probes or {}
        """Checks that the stores this API needs answer, for ``GET /readyz`` (ADR-0049)."""
        self.heartbeats = heartbeats
        """Which workers are alive, reported by ``GET /readyz``."""
        """Who started runs and decided fixes (ADR-0048); None records nothing."""
        self.flags = flags or FeatureFlags()
        """What is switched on right now (ADR-0060)."""
        self.most_waiting = most_waiting
        """How many runs may wait for a worker before new ones are refused; 0: any number."""
        self.alerts_start_runs = alerts_start_runs
        """False on a public demo server: each demo raises its own alert (ADR-0036)."""

    async def start(
        self,
        alert: Alert,
        key: str,
        budget: Budget | None = None,
        *,
        model_key: SecretStr | None = None,
        key_only_replay: bool = False,
        private: bool = False,
        prepare: Prepare | None = None,
    ) -> Started:
        """Save and queue a run for the alert, unless ``key`` already started one. The worker
        that takes it plans it first (ADR-0051), so this never waits for a model.

        Raises KeyReusedError when the key started a run for a different request,
        RequestInProgressError while the key's first request is still being saved, and
        QueueFullError, which forgets the key, when too many runs wait already. With
        ``model_key`` every model call of the run, planning included, uses that API key.

        Only Alertmanager uses ``key_only_replay``: its server-derived key identifies the
        firing alert even when its changing annotations differ on a later delivery.

        A ``private`` run can be read by its owner only (ADR-0071). ``prepare`` is told the run's
        id before anything can read or work on the run; if it fails, no run is started.
        """
        if model_key is not None and self.own_keys is None:
            msg = "this server takes no model keys"
            raise ValueError(msg)
        chosen = budget or self.default_budget
        digest = _digest(alert, chosen)
        graph = planning_graph(alert, private=private)
        run = Run.create(graph, created_at=self.clock.now(), budget=chosen)
        value = f"{run.id} {digest}"
        held = await self.idempotency.remember(key, value, self.key_ttl_s)
        if held is not None:
            return await self._replay(key, held, None if key_only_replay else digest)
        saved = False
        try:
            if self.most_waiting and await self.queue.waiting() >= self.most_waiting:
                raise QueueFullError
            if model_key is not None and self.own_keys is not None:
                await self.own_keys.put(run.id, model_key)  # before a worker can claim it
            if prepare is not None:
                await prepare(run.id)
            if isinstance(self.store, DurableStateStore):
                await self.store.save_for_dispatch(run)
                saved = True
                try:
                    await self.store.dispatch(self.queue, run.id)
                except Exception:
                    logger.exception("dispatch deferred for saved run %s", run.id)
            else:
                await self.store.save_run(run)
                await self.queue.enqueue(run.id, urgent=is_urgent(run))
        except BaseException:
            if not saved or not isinstance(self.store, DurableStateStore):
                await self.idempotency.forget(key, value)
            raise
        logger.info("started run %s for %s on %s", run.id, alert.name, alert.service)
        return Started(run, created=True)

    async def _replay(self, key: str, held: str, digest: str | None) -> Started:
        held_id, _, held_digest = held.partition(" ")
        if digest is not None and held_digest != digest:
            msg = f"the key {key!r} was already used for a different request"
            raise KeyReusedError(msg)
        run = await self.store.load_run(UUID(held_id))
        if run is None:
            msg = f"the first request with key {key!r} is still being processed"
            raise RequestInProgressError(msg)
        return Started(run, created=False)

    async def get(self, run_id: UUID) -> Run:
        run = await self.store.load_run(run_id)
        if run is None:
            raise RunNotFoundError(run_id)
        return run

    async def decide(
        self, run_id: UUID, decision: Decision, approver: str, comment: str | None = None
    ) -> Run:
        """A person approves or rejects the run's tested fix (see ``api.approvals``)."""
        run = await self.get(run_id)
        with run_span(run_id, "decision", {"incidentpilot.decision": decision.value}) as span:
            decided = await decide(
                run,
                decision,
                approver,
                comment,
                store=self.store,
                idempotency=self.idempotency,
                clock=self.clock,
                fixes=self.fixes,
            )
            span.set_attribute("incidentpilot.run.status", decided.status.value)
        await self._publish_decision(decided, decision)
        await self._remember(decided)
        return decided

    async def _remember(self, run: Run) -> None:
        """Runs that waited for a decision end here, not in a worker, so remember them here.
        A failure is logged, never raised: the decision is already saved."""
        incident = past_incident(run) if self.memory is not None else None
        if incident is None or self.memory is None:
            return
        try:
            await self.memory.remember(incident)
        except Exception:
            logger.warning("could not remember run %s in incident memory", run.id, exc_info=True)

    async def _publish_decision(self, run: Run, decision: Decision) -> None:
        if self.events is None or run.approval is None:
            return
        event = FixDecided(
            run_id=run.id,
            at=self.clock.now(),
            step_id=run.approval.step_id,
            decision=decision,
            status=run.status,
        )
        try:
            await self.events.publish(event)
        except Exception:
            logger.exception("could not record the decision on run %s as an event", run.id)

    async def from_alertmanager(self, payload: AlertmanagerPayload) -> list[AlertOutcome]:
        """Start one run per firing alert. A repeat of the same alert starts nothing new."""
        outcomes: list[AlertOutcome] = []
        for item in payload.alerts:
            fingerprint = item.fingerprint or _label_fingerprint(item.labels)
            if item.status != "firing":
                outcomes.append(AlertOutcome(fingerprint=fingerprint, ignored="resolved"))
                continue
            if not self.alerts_start_runs:
                outcomes.append(AlertOutcome(fingerprint=fingerprint, ignored="demo server"))
                continue
            alert = to_alert(item)
            if alert is None:
                outcomes.append(
                    AlertOutcome(fingerprint=fingerprint, ignored="no alertname or service label")
                )
                continue
            key = f"alertmanager:{fingerprint}:{item.starts_at.isoformat()}"
            try:
                started = await self.start(alert, key, key_only_replay=True)
            except RequestInProgressError:
                outcomes.append(AlertOutcome(fingerprint=fingerprint, duplicate=True))
                continue
            outcomes.append(
                AlertOutcome(
                    fingerprint=fingerprint, run_id=started.run.id, duplicate=not started.created
                )
            )
        return outcomes


def to_alert(item: AlertmanagerAlert) -> Alert | None:
    """The domain Alert for an Alertmanager alert, or None without alertname and service."""
    name = item.labels.get("alertname", "").strip()
    service = item.labels.get("service", "").strip()
    if not name or not service:
        return None
    raw = item.labels.get("severity", "").lower()
    severity = Severity(raw) if raw in set(Severity) else Severity.WARNING
    summary = item.annotations.get("summary") or item.annotations.get("description") or ""
    return Alert(
        name=name,
        service=service,
        severity=severity,
        summary=summary,
        labels=dict(item.labels),
        starts_at=item.starts_at,
    )


def _digest(alert: Alert, budget: Budget) -> str:
    body = json.dumps(
        {"alert": alert.model_dump(mode="json"), "budget": budget.model_dump(mode="json")},
        sort_keys=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()


def _label_fingerprint(labels: dict[str, str]) -> str:
    """Alertmanager's own fingerprint is a label hash; make one when it is missing."""
    return hashlib.sha256(json.dumps(labels, sort_keys=True).encode()).hexdigest()[:16]
