"""The offline benchmark (ADR-0043): the simulation follows the demo, and the numbers hold."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from benchmark import offline
from benchmark.catalog import load_benchmark


@pytest.fixture(scope="module")
def result() -> tuple[dict[str, offline.Tally], list[dict[str, object]]]:
    return offline.run(repeats=1, seed=3)


def test_every_scenario_is_scored_by_every_system(
    result: tuple[dict[str, offline.Tally], list[dict[str, object]]],
) -> None:
    tallies, rows = result
    scenarios = len(load_benchmark().scenarios)
    assert {name: len(t.scores) for name, t in tallies.items()} == dict.fromkeys(
        ("alert-only", "telemetry", "replay-before", "replay-after"), scenarios
    )
    assert len(rows) == 4 * scenarios


def test_the_telemetry_beats_the_fixed_rule_and_fixes_the_replayed_ranking(
    result: tuple[dict[str, offline.Tally], list[dict[str, object]]],
) -> None:
    tallies, _ = result
    assert tallies["telemetry"].rate("top1") >= tallies["alert-only"].rate("top1") + 30
    assert tallies["replay-after"].rate("top1") >= tallies["replay-before"].rate("top1") + 30
    after, before = tallies["replay-after"].brier(), tallies["replay-before"].brier()
    assert after is not None
    assert before is not None
    assert after < before


def test_the_simulation_is_seeded() -> None:
    catalog = load_benchmark()
    scenario = catalog.get("cascade-orders-error-rate-payments")
    deps = offline.dependencies()
    one = offline.collect(scenario, deps, random.Random("s"))[0]
    two = offline.collect(scenario, deps, random.Random("s"))[0]
    assert one == two


def test_a_cascade_shows_up_where_the_demo_would_show_it() -> None:
    scenario = load_benchmark().get("cascade-gateway-error-rate-payments")
    deps = offline.dependencies()
    seen = offline.observe(offline.faulted(scenario, deps), deps)
    assert seen["payments"].errors > 0.3
    assert seen["orders"].calls == {
        ("payments", "error"): pytest.approx(seen["orders"].calls[("payments", "error")])
    }
    assert seen["gateway"].errors > 0  # gateway fails because orders does
    assert seen["inventory"].errors == 0


def test_a_timeout_and_a_stopped_service_look_like_the_demo() -> None:
    deps = offline.dependencies()
    timeout = offline.observe(
        offline.faulted(load_benchmark().get("orders-inventory-timeout"), deps), deps
    )
    assert ("inventory", "timeout") in timeout["orders"].calls
    stopped = offline.faulted(load_benchmark().get("payments-down"), deps)
    assert stopped["payments"].down


def test_main_writes_the_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offline, "RESULTS", tmp_path)
    offline.main(["--repeats", "1", "--name", "t"])
    text = (tmp_path / "t.md").read_text(encoding="utf-8")
    assert "Top-1 root-cause accuracy" in text
    assert (tmp_path / "t.jsonl").stat().st_size > 0
