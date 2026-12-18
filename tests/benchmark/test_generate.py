"""The generated benchmark: 50+ labelled scenarios, reproducible, noise never on the root."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from benchmark.bench import read_subset
from benchmark.catalog import BENCHMARK_PATH, CATALOG_PATH, FaultStep, load_benchmark, load_catalog
from benchmark.generate import (
    HARD_KINDS,
    HELD_OUT_FAULTS,
    SEED,
    generate,
    held_out,
    main,
    render,
    render_held_out,
    root_faults,
)
from demo.common.faults import FaultType


def test_the_committed_file_is_what_the_generator_makes() -> None:
    assert BENCHMARK_PATH.read_text(encoding="utf-8") == render(generate(SEED))


def test_check_mode_passes_on_the_committed_file() -> None:
    assert main(["--check"]) == 0


def test_check_mode_fails_on_a_stale_file(tmp_path: Path) -> None:
    stale = tmp_path / "scenarios.yaml"
    stale.write_text("version: 1\nscenarios: []\n", encoding="utf-8")
    assert main(["--check", "--out", str(stale)]) == 1


def test_writes_a_file_that_loads(tmp_path: Path) -> None:
    out = tmp_path / "scenarios.yaml"
    assert main(["--out", str(out), "--seed", "7"]) == 0
    assert len(load_benchmark(out).scenarios) == len(generate(7).scenarios)


def test_the_same_seed_gives_the_same_set_and_another_seed_changes_timing() -> None:
    assert render(generate(SEED)) == render(generate(SEED))
    assert render(generate(SEED + 1)) != render(generate(SEED))


def test_at_least_fifty_scenarios_starting_with_the_ten_base_ones() -> None:
    benchmark = load_benchmark()
    base = load_catalog(CATALOG_PATH)
    assert len(benchmark.scenarios) >= 50
    assert [s.id for s in benchmark.scenarios[: len(base.scenarios)]] == [
        s.id for s in base.scenarios
    ]


def test_every_variant_is_labelled_with_family_timing_and_one_root_cause() -> None:
    variants = [s for s in load_benchmark().scenarios if s.family is not None]
    assert len(variants) >= 40
    families = Counter(s.family for s in variants)
    assert set(families) == {
        "error-rate",
        "latency",
        "slow-query",
        "memory-leak",
        "dependency-timeout",
        "bad-config",
        "service-down",
        "cascade",
        *HARD_KINDS,
    }
    for scenario in variants:
        assert scenario.warmup_s is not None
        if scenario.family == "cascade" or scenario.family in HARD_KINDS:
            assert not scenario.root_cause.accepts(scenario.expected_alert.service)
            assert root_faults(scenario), scenario.id
        else:
            assert scenario.expected_alert.service == scenario.root_cause.service
        assert scenario.id.startswith(scenario.family or "?")


def test_every_category_and_service_is_covered() -> None:
    scenarios = load_benchmark().scenarios
    assert {s.root_cause.category.value for s in scenarios} >= {
        "application",
        "database",
        "resource",
        "network",
        "config",
        "availability",
        "code_change",
    }
    assert {s.root_cause.service for s in scenarios} == {
        "gateway",
        "orders",
        "payments",
        "inventory",
    }


def test_noise_runs_on_another_service_and_only_in_noisy_scenarios() -> None:
    noisy = 0
    for scenario in load_benchmark().scenarios:
        noise = [s for s in scenario.injection if isinstance(s, FaultStep) and s.noise]
        assert bool(noise) == (
            scenario.id.endswith("-noisy") or scenario.family == "noisy-neighbour"
        )
        for step in noise:
            noisy += 1
            assert not scenario.root_cause.accepts(step.service)
            if step.type is not FaultType.LOG_NOISE:  # log noise leaves metrics alone
                assert step.service != scenario.expected_alert.service
    assert noisy >= 10


# ---- harder scenarios and the held-out set (IP-31) -------------------------------------------


def test_each_hard_kind_has_two_scenarios_whose_alert_fires_upstream_of_the_fault() -> None:
    hard = [s for s in load_benchmark().scenarios if s.family in HARD_KINDS]
    assert Counter(s.family for s in hard) == dict.fromkeys(HARD_KINDS, 2)
    for scenario in hard:
        assert scenario.expected_alert.service in {"gateway", "orders"}
        assert not scenario.root_cause.accepts(scenario.expected_alert.service)


def test_only_no_cause_scenarios_expect_no_cause_and_their_root_is_silent() -> None:
    for scenario in load_benchmark().scenarios:
        assert scenario.root_cause.expect_no_cause == (scenario.family == "no-cause")
        if scenario.family == "no-cause":
            assert {FaultType.QUIET_LOGS, FaultType.QUIET_METRICS} <= root_faults(scenario)
        if scenario.family == "missing-telemetry":
            assert FaultType.QUIET_LOGS in root_faults(scenario)
            assert FaultType.QUIET_METRICS not in root_faults(scenario)


def test_the_held_out_set_is_every_scenario_rooted_in_a_held_out_fault() -> None:
    catalog = load_benchmark()
    ids = held_out(catalog)
    assert ids
    assert read_subset("held-out").split(",") == ids
    for scenario in catalog.scenarios:
        assert (scenario.id in ids) == bool(root_faults(scenario) & HELD_OUT_FAULTS)


def test_no_tuning_subset_contains_a_held_out_scenario() -> None:
    held = set(held_out(load_benchmark()))
    assert held.isdisjoint(read_subset("nightly").split(","))


def test_generating_elsewhere_leaves_the_committed_held_out_file_alone(tmp_path: Path) -> None:
    out = tmp_path / "scenarios.yaml"
    assert main(["--out", str(out), "--seed", "7"]) == 0
    written = (tmp_path / "subsets" / "held-out.txt").read_text(encoding="utf-8")
    assert written == render_held_out(generate(7))
    assert main(["--check"]) == 0
