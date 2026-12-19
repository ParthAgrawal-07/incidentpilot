"""The eval runner: every benchmark scenario, every system, three repeats, one results table.

make up            # the stack, with the API started with INCIDENTPILOT_LLM_TEMPERATURE=0
make bench         # all generated scenarios (benchmark/scenarios.yaml)
python -m benchmark.bench --only payments-error-rate,orders-slow-query --repeats 1
python -m benchmark.bench --limit 15 --systems multi-agent
python -m benchmark.bench --subset nightly --repeats 1 --systems multi-agent,langgraph

For each scenario the runner injects the fault once, waits for its alert and then, while the
fault is still active, asks each system to diagnose the alert ``--repeats`` times. Every
diagnosis is appended to ``results/<name>.jsonl`` as it finishes, so a stopped run picks up
where it left off (scenarios with every diagnosis recorded are not injected again). At the end
the scores go to ``results/<name>.json`` and the table to ``results/<name>.md``. ADR-0021
explains the design and its limits.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from benchmark.catalog import BENCHMARK_PATH, RootCause, Scenario, load_benchmark
from benchmark.diagnosers import MULTI_AGENT, SINGLE_AGENT, Diagnoser, by_name
from benchmark.runner import ScenarioResult
from benchmark.scoring import Diagnosis, Score, SystemSummary, markdown_table, score, summarise

RESULTS_DIR = Path(__file__).with_name("results")
SUBSETS_DIR = Path(__file__).with_name("subsets")


class ScenarioOutcome(BaseModel):
    """Whether a scenario's fault raised its alert (only alerted scenarios are diagnosed)."""

    model_config = ConfigDict(frozen=True)

    scenario_id: str
    status: str
    seconds_to_alert: float | None = None
    ground_truth: RootCause
    error: str | None = None


class Journal:
    """The append-only record of a bench run, one JSON object per line."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.outcomes: dict[str, ScenarioOutcome] = {}
        self.diagnoses: dict[tuple[str, str, int], Diagnosis] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self._load(json.loads(line))

    def _load(self, record: dict[str, Any]) -> None:
        kind = record.pop("kind", None)
        if kind == "scenario":
            outcome = ScenarioOutcome.model_validate(record)
            self.outcomes[outcome.scenario_id] = outcome
        elif kind == "diagnosis":
            diagnosis = Diagnosis.model_validate(record)
            self.diagnoses[(diagnosis.system, diagnosis.scenario_id, diagnosis.repeat)] = diagnosis

    def _append(self, kind: str, item: BaseModel) -> None:
        line = json.dumps({"kind": kind, **item.model_dump(mode="json")})
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def record_outcome(self, outcome: ScenarioOutcome) -> None:
        self._append("scenario", outcome)
        self.outcomes[outcome.scenario_id] = outcome

    def record(self, diagnosis: Diagnosis) -> None:
        self._append("diagnosis", diagnosis)
        self.diagnoses[(diagnosis.system, diagnosis.scenario_id, diagnosis.repeat)] = diagnosis

    def has(self, system: str, scenario_id: str, repeat: int) -> bool:
        return (system, scenario_id, repeat) in self.diagnoses


def outcome_of(result: ScenarioResult) -> ScenarioOutcome:
    return ScenarioOutcome(
        scenario_id=result.scenario_id,
        status=result.status,
        seconds_to_alert=result.seconds_to_alert,
        ground_truth=result.ground_truth,
        error=result.error,
    )


class Runs(BaseModel):
    """What ``run`` hands back: the scores and the scenarios that never alerted."""

    model_config = ConfigDict(frozen=True)

    summaries: list[SystemSummary]
    scores: list[Score]
    not_alerted: list[ScenarioOutcome]
    cascades: list[SystemSummary] = []


RunScenario = Callable[[Scenario, Callable[[ScenarioResult], None]], ScenarioResult]


@dataclass
class Bench:
    """Runs scenarios one at a time and diagnoses each alert with every system."""

    run_scenario: RunScenario
    diagnosers: Sequence[Diagnoser]
    journal: Journal
    repeats: int = 3
    parallel: int = 1
    log: Callable[[str], None] = field(default=print)

    def pending(self, scenario_id: str) -> list[tuple[Diagnoser, int]]:
        return [
            (d, r)
            for d in self.diagnosers
            for r in range(1, self.repeats + 1)
            if not self.journal.has(d.name, scenario_id, r)
        ]

    def run(self, scenarios: Iterable[Scenario]) -> Runs:
        selected = {s.id: s for s in scenarios}
        for scenario in selected.values():
            prior = self.journal.outcomes.get(scenario.id)
            if prior and prior.ground_truth != scenario.root_cause:
                msg = f"ground truth changed for {scenario.id}, use a new journal"
                raise ValueError(msg)
            if not self.pending(scenario.id):
                if prior is None:
                    # Legacy journals wrote the outcome after the last diagnosis.
                    self.journal.record_outcome(
                        ScenarioOutcome(
                            scenario_id=scenario.id,
                            status="alerted",
                            ground_truth=scenario.root_cause,
                        )
                    )
                self.log(f"[{scenario.id}] already done, skipping")
                continue
            result = self.run_scenario(scenario, self._diagnose)
            if result.status != "alerted":
                self.journal.record_outcome(outcome_of(result))
                self.log(f"[{scenario.id}] {result.status}: not diagnosed")
        runs = self.results(set(selected))
        cross = {
            s.id for s in selected.values() if not s.root_cause.accepts(s.expected_alert.service)
        }
        return runs.model_copy(
            update={
                "cascades": summarise(
                    item for item in runs.scores if item.diagnosis.scenario_id in cross
                )
            }
        )

    def _diagnose(self, result: ScenarioResult) -> None:
        self.journal.record_outcome(outcome_of(result))
        todo = self.pending(result.scenario_id)

        def one(item: tuple[Diagnoser, int]) -> None:
            diagnoser, repeat = item
            diagnosis = diagnoser.diagnose(result, repeat)
            self.journal.record(diagnosis)
            self.log(
                f"[{result.scenario_id}] {diagnoser.name} #{repeat}: {diagnosis.status} "
                f"in {diagnosis.seconds:.0f}s"
            )

        with ThreadPoolExecutor(max_workers=max(1, self.parallel)) as pool:
            list(pool.map(one, todo))

    def results(self, selected: set[str]) -> Runs:
        outcomes = [o for o in self.journal.outcomes.values() if o.scenario_id in selected]
        truth = {o.scenario_id: o.ground_truth for o in outcomes}
        wanted = {d.name for d in self.diagnosers}
        scores = [
            score(d, truth[d.scenario_id])
            for d in self.journal.diagnoses.values()
            if d.system in wanted and d.repeat <= self.repeats and d.scenario_id in truth
        ]
        scores.sort(key=lambda s: (s.diagnosis.system, s.diagnosis.scenario_id, s.diagnosis.repeat))
        order = {d.name: i for i, d in enumerate(self.diagnosers)}
        summaries = sorted(summarise(scores), key=lambda s: order.get(s.system, len(order)))
        not_alerted = [
            o
            for o in outcomes
            if o.status != "alerted"
            and not any(s.diagnosis.scenario_id == o.scenario_id for s in scores)
        ]
        return Runs(summaries=summaries, scores=scores, not_alerted=not_alerted)


def render_markdown(name: str, runs: Runs, scenarios: int) -> str:
    lines = [f"# Benchmark {name}", "", markdown_table(runs.summaries)]
    diagnosed = len({s.diagnosis.scenario_id for s in runs.scores})
    lines.append(f"{diagnosed} of {scenarios} scenarios diagnosed.")
    if runs.cascades:
        lines += ["", "## Cross-service incidents", "", markdown_table(runs.cascades)]
    if runs.not_alerted:
        lines += ["", "Scenarios whose alert never fired (not scored):", ""]
        lines += [f"- {o.scenario_id}: {o.status}" for o in runs.not_alerted]
    return "\n".join(lines) + "\n"


def write_results(name: str, out: Path, runs: Runs, settings: dict[str, Any]) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    payload = {
        "name": name,
        "written_at": datetime.now(UTC).isoformat(),
        "settings": settings,
        **runs.model_dump(mode="json"),
    }
    json_path = out / f"{name}.json"
    json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md_path = out / f"{name}.md"
    md_path.write_text(render_markdown(name, runs, settings["scenarios"]), encoding="utf-8")
    return json_path, md_path


def read_subset(name_or_path: str) -> str:
    """The ids in a subset file (``benchmark/subsets/<name>.txt`` or a path), comma-joined."""
    path = Path(name_or_path)
    if not path.exists():
        path = SUBSETS_DIR / f"{name_or_path}.txt"
    lines = path.read_text(encoding="utf-8").splitlines()
    return ",".join(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def select(scenarios: Sequence[Scenario], only: str | None, limit: int | None) -> list[Scenario]:
    chosen = list(scenarios)
    if only:
        ids = [i.strip() for i in only.split(",") if i.strip()]
        known = {s.id: s for s in chosen}
        missing = [i for i in ids if i not in known]
        if missing:
            raise KeyError(f"unknown scenario id(s): {', '.join(missing)}")
        chosen = [known[i] for i in ids]
    return chosen[:limit] if limit is not None else chosen


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--catalog", type=Path, default=BENCHMARK_PATH)
    parser.add_argument(
        "--systems",
        default=f"{MULTI_AGENT},{SINGLE_AGENT},alert-only",
        help="comma-separated systems to score: multi-agent, single-agent, langgraph, "
        "alert-only, or the component ladder llm-only, core, core-v2, core-no-critic, "
        "core-keyword-search, core-memory (default: multi-agent,single-agent,alert-only)",
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--parallel",
        type=int,
        default=1,
        help="diagnoses run at once while a fault is active (scenarios always run one by one)",
    )
    parser.add_argument("--only", help="comma-separated scenario ids")
    parser.add_argument(
        "--subset", help="a file of ids, or a name in benchmark/subsets/ (e.g. nightly)"
    )
    parser.add_argument("--limit", type=int, help="first N scenarios only")
    parser.add_argument("--name", default=datetime.now(UTC).strftime("%Y-%m-%d"))
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    parser.add_argument("--api-url", default="http://127.0.0.1:8800")
    parser.add_argument("--timeout", type=float, default=240.0, help="seconds to wait for alerts")
    parser.add_argument("--rps", type=float, default=5.0, help="load while a scenario runs")
    parser.add_argument("--list", action="store_true", help="list the scenarios and exit")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    catalog = load_benchmark(args.catalog)
    try:
        only = read_subset(args.subset) if args.subset else args.only
        scenarios = select(catalog.scenarios, only, args.limit)
    except (KeyError, OSError) as exc:
        print(exc.args[0] if isinstance(exc, KeyError) else exc, file=sys.stderr)
        return 2
    if args.list:
        for scenario in scenarios:
            print(f"{scenario.id:44} {scenario.root_cause.service:10} {scenario.title}")
        return 0
    try:
        diagnosers = by_name([s.strip() for s in args.systems.split(",")], args.api_url)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    from benchmark.runner import RunnerSettings, ScenarioRunner
    from benchmark.stack import ComposeStack, LoadgenProcess

    runner = ScenarioRunner(
        stack=ComposeStack(),
        load=LoadgenProcess(rps=args.rps),
        catalog_dir=args.catalog.parent,
        settings=RunnerSettings(alert_timeout_s=args.timeout),
    )
    bench = Bench(
        run_scenario=lambda scenario, during: runner.run(scenario, during=during),
        diagnosers=diagnosers,
        journal=Journal(args.out / f"{args.name}.jsonl"),
        repeats=args.repeats,
        parallel=args.parallel,
    )
    runs = bench.run(scenarios)
    settings = {
        "catalog": str(args.catalog),
        "scenario_ids": [s.id for s in scenarios],
        "scenarios": len(scenarios),
        "systems": [d.name for d in diagnosers],
        "repeats": args.repeats,
        "parallel": args.parallel,
    }
    json_path, md_path = write_results(args.name, args.out, runs, settings)
    print(md_path.read_text(encoding="utf-8"))
    print(f"results: {json_path}")
    return 0 if runs.scores else 1


if __name__ == "__main__":
    raise SystemExit(main())
