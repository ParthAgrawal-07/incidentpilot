"""Turn mutmut's CI stats into a mutation score, a Markdown summary and a pass/fail gate.

Score = (killed + timeout) / (all mutants that ran). A timeout counts as detected because
the tests noticed the behaviour changed. Mutants with no covering test count as survivors.

    python tools/mutation_score.py mutants/mutmut-cicd-stats.json --min 80
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def score(stats: dict[str, int]) -> tuple[float, int, int]:
    """Return (score in percent, detected, considered)."""
    detected = stats.get("killed", 0) + stats.get("timeout", 0)
    considered = stats.get("total", 0) - stats.get("skipped", 0)
    if considered <= 0:
        return 100.0, detected, considered
    return 100.0 * detected / considered, detected, considered


def render(stats: dict[str, int], value: float, minimum: float) -> str:
    verdict = "passed" if value >= minimum else "FAILED"
    rows = "\n".join(f"| {key} | {count} |" for key, count in sorted(stats.items()))
    return (
        f"### Mutation testing: {value:.1f}% ({verdict}, gate {minimum:.0f}%)\n\n"
        f"| outcome | mutants |\n| --- | ---: |\n{rows}\n\n"
        "List survivors with `uv run --group mutation mutmut results` and inspect one with "
        "`mutmut show <name>`.\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stats", type=Path)
    parser.add_argument("--min", type=float, default=80.0, help="minimum score in percent")
    args = parser.parse_args(argv)
    stats = json.loads(args.stats.read_text(encoding="utf-8"))
    value, detected, considered = score(stats)
    report = render(stats, value, args.min)
    print(report)
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write(report)
    print(f"mutation score {value:.1f}% ({detected}/{considered} detected)")
    return 0 if value >= args.min else 1


if __name__ == "__main__":
    sys.exit(main())
