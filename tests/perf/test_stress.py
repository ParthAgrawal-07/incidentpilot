"""Stress test: push past capacity, find the breaking point, and check the system recovers.

A staircase of shoppers (tests/perf/stress_shape.py) climbs until STRESS_MAX_USERS. For each
step we record throughput, errors and p95 latency, and call the first step that breaks the
service-level objective (errors over 5% or p95 over STRESS_SLO_P95_MS) the breaking point.
The test passes when:
  * the first step (normal traffic) is still within the objective, and
  * after the stress stops, every service is healthy and checkouts succeed again within
    60 s, and no demo container was restarted (no crash or out-of-memory kill).
A report goes to reports/perf/stress-summary.json and .md.
"""

import json
import shutil
import subprocess
from collections import defaultdict

import httpx
import pytest

from tests.perf.conftest import (
    PERF_DIR,
    REPORTS,
    HistoryRow,
    env_number,
    read_history,
    run_locust,
)
from tests.support.stack import StackUrls, wait_until

pytestmark = [pytest.mark.stress, pytest.mark.timeout(900)]

DEMO_CONTAINERS = ("gateway", "orders", "payments", "inventory")


def _restart_counts() -> dict[str, int] | None:
    """Restart count per demo container, or None when Docker is not available here."""
    docker = shutil.which("docker")
    if docker is None:
        return None
    out = subprocess.run(  # noqa: S603 - fixed argv
        [docker, "compose", "ps", "--all", "--format", "{{.Service}} {{.ID}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        return None
    ids = dict(line.split() for line in out.stdout.splitlines() if line.strip())
    counts: dict[str, int] = {}
    for service in DEMO_CONTAINERS:
        if service in ids:
            inspect = subprocess.run(  # noqa: S603 - fixed argv
                [docker, "inspect", "--format", "{{.RestartCount}}", ids[service]],
                capture_output=True,
                text=True,
                check=False,
            )
            counts[service] = int(inspect.stdout.strip() or 0)
    return counts


def _steps(history: list[HistoryRow]) -> list[dict[str, float]]:
    """Average the per-second history into one row per user count."""
    grouped: dict[int, list[HistoryRow]] = defaultdict(list)
    for row in history:
        if row.users > 0 and row.rps > 0:
            grouped[row.users].append(row)
    steps = []
    for users, rows in sorted(grouped.items()):
        rps = sum(r.rps for r in rows) / len(rows)
        failures = sum(r.failures_per_s for r in rows) / len(rows)
        steps.append(
            {
                "users": users,
                "rps": round(rps, 2),
                "error_ratio": round(failures / rps, 4) if rps else 1.0,
                "p95_ms": max(r.p95_ms for r in rows),
            }
        )
    return steps


def test_stress_finds_breaking_point_and_recovers(stack: StackUrls) -> None:
    restarts_before = _restart_counts()
    prefix = run_locust(
        "stress",
        stack.gateway,
        ["-f", f"{PERF_DIR / 'locustfile.py'},{PERF_DIR / 'stress_shape.py'}"],
    )
    steps = _steps(read_history(prefix))
    slo_p95 = env_number("STRESS_SLO_P95_MS", 2000)
    slo_errors = env_number("STRESS_SLO_ERROR_RATIO", 0.05)
    breaking = next(
        (s for s in steps if s["error_ratio"] > slo_errors or s["p95_ms"] > slo_p95), None
    )
    summary = {
        "slo": {"p95_ms": slo_p95, "error_ratio": slo_errors},
        "steps": steps,
        "breaking_point_users": breaking["users"] if breaking else None,
        "max_rps_within_slo": max(
            (s["rps"] for s in steps if breaking is None or s["users"] < breaking["users"]),
            default=0.0,
        ),
    }
    (REPORTS / "stress-summary.json").write_text(json.dumps(summary, indent=2))
    table = ["| users | req/s | errors | p95 ms |", "| ---: | ---: | ---: | ---: |"]
    table += [
        f"| {s['users']:.0f} | {s['rps']} | {s['error_ratio']:.1%} | {s['p95_ms']:.0f} |"
        for s in steps
    ]
    note = f"Breaking point: {summary['breaking_point_users'] or 'not reached'} users"
    (REPORTS / "stress-summary.md").write_text("\n".join([note, "", *table]) + "\n")

    assert steps, "Locust recorded no traffic"
    first = steps[0]
    assert first["error_ratio"] <= slo_errors, f"normal traffic already fails: {first}"
    assert first["p95_ms"] <= slo_p95, f"normal traffic already too slow: {first}"

    with httpx.Client(timeout=5) as http:

        def recovered() -> bool:
            healthy = all(
                http.get(f"{url}/health").status_code == 200
                for url in stack.demo_services().values()
            )
            return healthy and all(
                http.get(f"{stack.gateway}/checkout").status_code == 200 for _ in range(10)
            )

        wait_until(recovered, timeout_s=60, what="the stack to recover after stress", every_s=3)

    restarts_after = _restart_counts()
    if restarts_before is not None and restarts_after is not None:
        assert restarts_after == restarts_before, "a demo container restarted during stress"
