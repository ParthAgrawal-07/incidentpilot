"""Error tracking (ADR-0062): what is reported, what never leaves, and the worker's alive file."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
import sentry_sdk
from pydantic import SecretStr
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport
from sentry_sdk.types import Event

from incidentpilot.adapters.error_reports import QUIET_S, _Cleaner, error_reports
from incidentpilot.adapters.heartbeats import FileHeartbeats, InMemoryHeartbeats
from incidentpilot.orchestrator.tracing import working_on

DSN = SecretStr("https://0123456789abcdef0123456789abcdef@o1.ingest.sentry.io/2")
logger = logging.getLogger("incidentpilot.test")


class Captured(Transport):
    def __init__(self) -> None:
        super().__init__()
        self.envelopes: list[Envelope] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)

    @property
    def text(self) -> str:
        return "\n".join(e.serialize().decode() for e in self.envelopes)

    @property
    def events(self) -> list[Event]:
        return [event for e in self.envelopes if (event := e.get_event()) is not None]


@pytest.fixture
def sentry() -> Iterator[Captured]:
    sent = Captured()
    assert error_reports(DSN, "incidentpilot-api", "production", transport=sent)
    yield sent
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


def fail(message: str) -> None:
    password = "hunter2-in-a-variable"  # noqa: S105
    raise ValueError(message + password[:0])


def test_an_error_is_reported_with_its_place_and_run(sentry: Captured) -> None:
    run_id = uuid4()
    with working_on(run_id):
        try:
            fail("no such service")
        except ValueError:
            logger.exception("run %s failed for %s", run_id, "ada@example.org")
    [event] = sentry.events
    [error] = event["exception"]["values"]
    assert (error["type"], error["value"]) == ("ValueError", "no such service")
    assert error["stacktrace"]["frames"][-1]["function"] == "fail"
    assert event["logentry"] == {"message": "run %s failed for %s"}
    assert event["tags"] == {"service": "incidentpilot-api", "run_id": str(run_id)}
    assert (event["level"], event["environment"]) == ("error", "production")


def test_nothing_about_a_person_leaves(sentry: Captured) -> None:
    sentry_sdk.set_user({"email": "ada@example.org"})
    sentry_sdk.set_tag("who", "ada@example.org")
    try:
        try:
            fail("duplicate key\nDETAIL: Key (email)=(ada@example.org) already exists.")
        except ValueError as error:
            raise RuntimeError("sign-up of ada@example.org with gsk_" + "a1B2" * 13) from error
    except RuntimeError:
        logger.exception("could not add %s", "ada@example.org", extra={"email": "ada@example.org"})
    [event] = sentry.events
    assert [e["value"].split()[0] for e in event["exception"]["values"]] == ["duplicate", "sign-up"]
    said = "".join(e["value"] for e in event["exception"]["values"])
    assert not any(private in said for private in ("ada@", "gsk_a1B2", "DETAIL"))
    assert not {"user", "extra", "request", "breadcrumbs", "contexts", "modules"} & set(event)
    assert "vars" not in sentry.text


def test_warnings_are_not_reported(sentry: Captured) -> None:
    logger.warning("slow")
    assert not sentry.events


def test_the_same_error_is_reported_once_in_five_minutes(sentry: Captured) -> None:
    for name in ("a", "b", "c"):
        logger.error("could not reach %s", name)
    logger.error("something else")
    assert len(sentry.events) == 2


def test_an_error_is_reported_again_after_a_while_and_memory_is_bounded() -> None:
    now = 0.0
    clean = _Cleaner("s", monotonic=lambda: now)
    event: Event = {"logger": "l", "logentry": {"message": "m"}}
    assert clean(event, {}) is not None
    assert clean(event, {}) is None
    now = QUIET_S
    assert clean(event, {}) is not None
    for n in range(2000):
        clean({"logger": "l", "logentry": {"message": f"m{n}"}}, {})
    assert len(clean._sent) <= 500


@pytest.mark.parametrize("dsn", [None, SecretStr(""), SecretStr(" "), SecretStr("not a dsn")])
def test_without_a_right_dsn_nothing_is_set_up(dsn: SecretStr | None) -> None:
    assert not error_reports(dsn, "incidentpilot-api", "local")
    assert not sentry_sdk.get_client().is_active()


async def test_the_worker_touches_its_file_even_while_redis_is_away(tmp_path: Path) -> None:
    class Away(InMemoryHeartbeats):
        async def beat(self, worker_id: str, ttl_s: float) -> None:
            raise ConnectionError

    file = tmp_path / "alive"
    with pytest.raises(ConnectionError):
        await FileHeartbeats(file, Away()).beat("w", 1)
    assert file.exists()
    beats = FileHeartbeats(file, InMemoryHeartbeats())
    await beats.beat("w", 60)
    assert await beats.alive() == ["w"]
    await beats.gone("w")
    assert not file.exists()
    assert await beats.alive() == []
