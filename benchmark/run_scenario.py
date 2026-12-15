"""Run fault scenarios from benchmark/faults.yaml against the running stack (`make up` first).

python -m benchmark.run_scenario --list
python -m benchmark.run_scenario payments-error-rate
python -m benchmark.run_scenario --all
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from benchmark.catalog import CATALOG_PATH, load_catalog
from benchmark.runner import RunnerSettings, ScenarioRunner, save_result
from benchmark.stack import REPO_ROOT, ComposeStack, LoadgenProcess


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("scenario", nargs="?", help="scenario id")
    target.add_argument("--all", action="store_true", help="run every scenario in order")
    target.add_argument("--list", action="store_true", help="list scenario ids and exit")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "benchmark" / "results")
    parser.add_argument(
        "--timeout", type=float, default=240.0, help="seconds to wait for the alert"
    )
    parser.add_argument("--rps", type=float, default=5.0, help="load while the scenario runs")
    args = parser.parse_args(argv)

    catalog = load_catalog()
    if args.list:
        for scenario in catalog.scenarios:
            print(f"{scenario.id:36} {scenario.title}")
        return 0

    try:
        scenarios = catalog.scenarios if args.all else [catalog.get(args.scenario)]
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 2
    runner = ScenarioRunner(
        stack=ComposeStack(),
        load=LoadgenProcess(rps=args.rps),
        catalog_dir=CATALOG_PATH.parent,
        settings=RunnerSettings(alert_timeout_s=args.timeout),
    )
    failed = 0
    for scenario in scenarios:
        result = runner.run(scenario)
        path = save_result(result, args.out)
        seconds = (
            f" after {result.seconds_to_alert}s" if result.seconds_to_alert is not None else ""
        )
        print(f"[{scenario.id}] {result.status}{seconds} -> {path}")
        if result.error:
            print(f"[{scenario.id}] error: {result.error}", file=sys.stderr)
        failed += result.status != "alerted"
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
