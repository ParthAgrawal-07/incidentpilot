"""The v2 optimization flag (IP-24, ADR-0031): empty is v1, names are checked."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from incidentpilot.config import ALL_OPTIMIZATIONS, Optimization, Settings


def test_v1_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INCIDENTPILOT_OPTIMIZATIONS", raising=False)
    assert Settings(_env_file=None).optimizations == frozenset()


def test_an_empty_variable_is_v1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INCIDENTPILOT_OPTIMIZATIONS", " , ")
    assert Settings(_env_file=None).optimizations == frozenset()


def test_an_unknown_name_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INCIDENTPILOT_OPTIMIZATIONS", "make_it_fast")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("name", sorted(o.value for o in Optimization))
def test_each_known_name_turns_on_only_itself(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INCIDENTPILOT_OPTIMIZATIONS", f" {name} ,")
    settings = Settings(_env_file=None)
    assert {o for o in Optimization if settings.optimized(o)} == {Optimization(name)}


def test_all_optimizations_lists_every_name() -> None:
    assert frozenset(Optimization) == ALL_OPTIMIZATIONS
    assert Settings(optimizations=ALL_OPTIMIZATIONS).optimizations == ALL_OPTIMIZATIONS
