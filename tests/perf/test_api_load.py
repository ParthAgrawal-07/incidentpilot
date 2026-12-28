"""Load test of IncidentPilot's own API: many readers must meet the latency and error budget.

Needs the one-VM deploy (`make deploy-up`) and the ids of finished runs in LOAD_API_RUNS, which
`make test-load-api` fills in. Default profile: 50 people for 60 s. Override with LOAD_API_USERS,
LOAD_API_DURATION, LOAD_API_P95_MS, LOAD_API_MAX_FAILURE_RATIO and LOAD_API_MIN_RPS.
"""

import os

import pytest

from tests.perf.conftest import PERF_DIR, REPORTS, env_number, read_summary, run_locust

pytestmark = [pytest.mark.load_api, pytest.mark.timeout(900)]


def test_many_readers_meet_the_latency_and_error_budget() -> None:
    assert os.getenv("LOAD_API_RUNS"), "no runs to read: use `make test-load-api`"
    users = int(env_number("LOAD_API_USERS", 50))
    prefix = run_locust(
        "load-api",
        os.getenv("API", "http://127.0.0.1:8800"),
        [
            "-f",
            str(PERF_DIR / "api_locustfile.py"),
            "--users",
            str(users),
            "--spawn-rate",
            str(max(1, users // 5)),
            "--run-time",
            f"{int(env_number('LOAD_API_DURATION', 60))}s",
        ],
    )
    result = read_summary(prefix)
    (REPORTS / "load-api-summary.md").write_text(
        "## Load test of the API\n\n"
        "| people | requests | req/s | errors | p50 ms | p95 ms | p99 ms |\n"
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |\n"
        f"| {users} | {result.requests} | {result.rps:.1f} | {result.failure_ratio:.2%} "
        f"| {result.p50_ms:.0f} | {result.p95_ms:.0f} | {result.p99_ms:.0f} |\n"
    )

    assert result.failure_ratio <= env_number("LOAD_API_MAX_FAILURE_RATIO", 0.01), result
    assert result.p95_ms <= env_number("LOAD_API_P95_MS", 500), result
    assert result.rps >= env_number("LOAD_API_MIN_RPS", 40), result
