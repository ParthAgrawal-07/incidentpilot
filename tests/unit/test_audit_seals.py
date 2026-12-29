"""The seals of the audit log (ADR-0067)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot import __main__, bootstrap
from incidentpilot.config import Settings
from incidentpilot.domain.audit import (
    FIRST,
    AuditCheck,
    AuditEvent,
    Outcome,
    Seal,
    check_seals,
    seal_after,
)

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
Chain = list[tuple[Seal, AuditEvent]]


def chain(actors: list[str]) -> Chain:
    made: Chain = []
    last = FIRST
    for n, actor in enumerate(actors):
        event = AuditEvent(
            at=NOW + timedelta(seconds=n), actor=actor, action="runs:start", outcome=Outcome.ALLOWED
        )
        last = seal_after(last, event)
        made.append((last, event))
    return made


@given(st.lists(st.text(max_size=20), min_size=1, max_size=8), st.data())
def test_any_changed_or_missing_event_is_found(actors: list[str], data: st.DataObject) -> None:
    good = chain(actors)
    assert check_seals(good) == AuditCheck(good[-1][0])
    at = data.draw(st.integers(0, len(good) - 1))
    seal, event = good[at]
    changed = event.model_copy(update={"outcome": Outcome.DENIED})
    assert check_seals([*good[:at], (seal, changed), *good[at + 1 :]]).broken_at == at + 1
    if at < len(good) - 1:  # one taken off the end leaves no gap: the ADR says how that shows
        assert check_seals([*good[:at], *good[at + 1 :]]).broken_at == at + 1


def test_a_log_can_be_checked_in_parts() -> None:
    good = chain(["ada", "bob", "cy"])
    first = check_seals(good[:2])
    assert check_seals(good[2:], first) == check_seals(good)
    broken = AuditCheck(good[0][0], 2)
    assert check_seals(good[1:], broken) == broken


def test_the_time_zone_a_database_answers_in_does_not_matter() -> None:
    [(seal, event)] = chain(["ada"])
    there = event.model_copy(update={"at": event.at.astimezone(timezone(timedelta(hours=5.5)))})
    assert seal_after(FIRST, there) == seal


@pytest.mark.parametrize(
    ("found", "code", "says"),
    [
        (AuditCheck(Seal(12, "abc")), 0, "12 events, none changed. The newest seal: abc"),
        (AuditCheck(), 0, "0 events"),
        (AuditCheck(Seal(4, "abc"), 5), 1, "event 5 was changed or is missing"),
    ],
)
def test_the_command_says_what_it_found(
    found: AuditCheck,
    code: int,
    says: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def check() -> AuditCheck:
        return found

    monkeypatch.setattr(bootstrap, "check_audit_log", check)
    monkeypatch.setattr(bootstrap, "logs", lambda _process: None)
    assert __main__.main(["audit"]) == code
    assert says in capsys.readouterr().out


async def test_there_is_nothing_to_check_without_a_database() -> None:
    with pytest.raises(RuntimeError, match="INCIDENTPILOT_DATABASE_URL"):
        await bootstrap.check_audit_log(Settings(database_url=None))
