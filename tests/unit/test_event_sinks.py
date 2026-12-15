import logging
from uuid import uuid4

import pytest

from incidentpilot.adapters.events import FanOutEventSink, LoggingEventSink
from incidentpilot.adapters.memory import InMemoryEventSink
from incidentpilot.domain.events import RunEvent, StepFailed, StepStarted
from tests.support.orchestration import NOW

RUN = uuid4()


async def test_logging_sink_logs_info_and_failures_as_warnings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="incidentpilot.runs")
    sink = LoggingEventSink()
    await sink.publish(StepStarted(run_id=RUN, at=NOW, step_id="a", attempt=1))
    await sink.publish(StepFailed(run_id=RUN, at=NOW, step_id="a", attempts=1, error="x"))
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.INFO, "run event step_started"),
        (logging.WARNING, "run event step_failed"),
    ]
    assert caplog.records[0].event["step_id"] == "a"  # type: ignore[attr-defined]


async def test_fan_out_reaches_every_sink_even_after_one_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Broken:
        async def publish(self, event: RunEvent) -> None:
            raise OSError("down")

    first, last = InMemoryEventSink(), InMemoryEventSink()
    event = StepStarted(run_id=RUN, at=NOW, step_id="a", attempt=1)
    await FanOutEventSink([first, Broken(), last]).publish(event)
    assert first.events == [event] == last.events
    assert "failed" in caplog.text
