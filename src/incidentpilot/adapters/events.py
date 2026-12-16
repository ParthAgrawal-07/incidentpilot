"""Event sinks that are not storage: logging and fan-out to several sinks."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from incidentpilot.domain.events import RunEvent
from incidentpilot.domain.ports.event_sink import EventSink

_FAILURES = {"step_failed", "step_retrying", "claim_dropped"}


class LoggingEventSink:
    """Writes each event as one structured log line (JSON fields in ``extra``)."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._logger = logger or logging.getLogger("incidentpilot.runs")

    async def publish(self, event: RunEvent) -> None:
        level = logging.WARNING if event.kind in _FAILURES else logging.INFO
        fields = event.model_dump(mode="json")
        self._logger.log(level, "run event %s", event.kind, extra={"event": fields})


class FanOutEventSink:
    """Sends every event to several sinks, in order. One failing sink does not stop the rest."""

    def __init__(self, sinks: Sequence[EventSink]) -> None:
        self._sinks = tuple(sinks)
        self._logger = logging.getLogger(__name__)

    async def publish(self, event: RunEvent) -> None:
        for sink in self._sinks:
            try:
                await sink.publish(event)
            except Exception:
                self._logger.exception("event sink %r failed", sink)
