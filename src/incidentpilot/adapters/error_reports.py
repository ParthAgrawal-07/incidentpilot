"""Error tracking (ADR-0062): every ERROR log line goes to Sentry, grouped and with its stack.

Off without a DSN. ``_Cleaner`` builds a new event from a short list of parts instead of taking
parts out, so a field that a later version of the SDK adds is not sent either. What leaves is where
in our code it went wrong, the kind of error, the first line of its message without secrets and
email addresses, and the run's id. Requests, headers, variables and people are never sent.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, cast

import sentry_sdk
from pydantic import SecretStr
from sentry_sdk.integrations.atexit import AtexitIntegration
from sentry_sdk.integrations.dedupe import DedupeIntegration
from sentry_sdk.integrations.excepthook import ExcepthookIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.transport import Transport
from sentry_sdk.types import Event, Hint
from sentry_sdk.utils import BadDsn

from incidentpilot.domain.guardrails import redacted
from incidentpilot.orchestrator.tracing import current_run_id

logger = logging.getLogger("incidentpilot.errors")

QUIET_S = 300.0
"""The same error is sent once in this time, so a loop of failures cannot use up a free plan."""
REMEMBERED = 500
MESSAGE = 200
KEPT = ("event_id", "timestamp", "platform", "level", "logger", "environment", "sdk")


class _Cleaner:
    def __init__(self, service: str, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._service = service
        self._monotonic = monotonic
        self._sent: dict[tuple[str, ...], float] = {}

    def __call__(self, event: Event, hint: Hint) -> Event | None:
        raw = cast(dict[str, Any], event)
        errors = [self._error(e) for e in (raw.get("exception") or {}).get("values") or []]
        template = self._line((raw.get("logentry") or {}).get("message"))
        if self._seen_lately((str(raw.get("logger")), template, *map(_place, errors))):
            return None
        clean = {key: raw[key] for key in KEPT if key in raw}
        clean["server_name"] = self._service
        clean["tags"] = {"service": self._service}
        run_id = current_run_id()
        if run_id is not None:
            clean["tags"]["run_id"] = str(run_id)
        if template:
            # The words of the log line in our code, never the values filled into them.
            clean["logentry"] = {"message": template}
        if errors:
            clean["exception"] = {"values": errors}
        return cast(Event, clean)

    @staticmethod
    def _line(text: object) -> str:
        """The first line only: databases and validators put people's values in the later ones."""
        first = str(text or "").strip().partition("\n")[0]
        return redacted(first)[:MESSAGE]

    def _error(self, error: dict[str, Any]) -> dict[str, Any]:
        frames = (error.get("stacktrace") or {}).get("frames") or []
        for frame in frames:
            frame.pop("vars", None)
        return {
            "type": error.get("type"),
            "module": error.get("module"),
            "value": self._line(error.get("value")),
            "mechanism": error.get("mechanism"),
            "stacktrace": {"frames": frames},
        }

    def _seen_lately(self, key: tuple[str, ...]) -> bool:
        now = self._monotonic()
        if now - self._sent.get(key, float("-inf")) < QUIET_S:
            return True
        self._sent.pop(key, None)
        self._sent[key] = now
        if len(self._sent) > REMEMBERED:
            del self._sent[next(iter(self._sent))]
        return False


def _place(error: dict[str, Any]) -> str:
    frames = error["stacktrace"]["frames"]
    last = frames[-1] if frames else {}
    return f"{error['type']} {last.get('filename')}:{last.get('lineno')}"


def error_reports(
    dsn: SecretStr | None, service: str, environment: str, *, transport: Transport | None = None
) -> bool:
    """Send this process's errors to Sentry; say whether it is on. A wrong DSN must not keep the
    app from starting, so that is only logged. Sending happens in a thread of its own."""
    if dsn is None or not dsn.get_secret_value().strip():
        return False
    try:
        sentry_sdk.init(
            dsn=dsn.get_secret_value().strip(),
            environment=environment,
            before_send=_Cleaner(service),
            default_integrations=False,
            auto_enabling_integrations=False,
            integrations=[
                LoggingIntegration(level=None, breadcrumb_level=None, event_level=logging.ERROR),
                ExcepthookIntegration(),
                DedupeIntegration(),
                AtexitIntegration(callback=lambda pending, timeout: None),
            ],
            data_collection={
                "user_info": False,
                "http_bodies": [],
                "database_query_data": False,
                "stack_frame_variables": False,
            },
            max_breadcrumbs=0,
            auto_session_tracking=False,
            send_client_reports=False,
            trace_propagation_targets=[],
            transport=transport,
        )
    except BadDsn:
        logger.warning("INCIDENTPILOT_SENTRY_DSN is not a Sentry DSN; errors are not reported")
        return False
    return True
