"""Logs as one JSON object per line, for Loki and other tools that read fields (ADR-0053).

Every line has ``ts``, ``level``, ``logger``, ``service`` and ``message``. Lines written while a
run is worked have its ``run_id``, and lines inside a span have ``trace_id`` and ``span_id``, so
one click leads from a log line to its trace. Fields passed as ``extra`` are kept. On a laptop
the logs stay plain text.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import TextIO

from opentelemetry import trace

from incidentpilot.orchestrator.tracing import current_run_id

TEXT = "%(asctime)s %(levelname)s %(name)s %(message)s"
_STANDARD = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "color_message"}


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "service": self._service,
            "logger": record.name,
            "message": record.getMessage(),
        }
        run_id = current_run_id()
        if run_id is not None:
            line["run_id"] = str(run_id)
        span = trace.get_current_span().get_span_context()
        if span.is_valid:
            line["trace_id"] = trace.format_trace_id(span.trace_id)
            line["span_id"] = trace.format_span_id(span.span_id)
        line.update({k: v for k, v in vars(record).items() if k not in _STANDARD})
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False, default=str)


def setup_logging(
    service: str, *, level: str = "INFO", as_json: bool = False, stream: TextIO | None = None
) -> None:
    """Send every log line of this process to ``stream`` (stderr), replacing earlier handlers."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter(service) if as_json else logging.Formatter(TEXT))
    logging.basicConfig(level=level.upper(), handlers=[handler], force=True)
    # Each outgoing call is already a span; httpx would log its full address as well.
    logging.getLogger("httpx").setLevel(logging.WARNING)
