"""Load test: expected traffic must meet the latency and error budget.

Default profile: 20 shoppers for 60 s against the gateway (each checkout crosses all four
services). Override with LOAD_USERS, LOAD_DURATION, LOAD_P95_MS, LOAD_MAX_FAILURE_RATIO,
LOAD_MIN_RPS.
"""

import json

import pytest

from tests.perf.conftest import PERF_DIR, REPORTS, env_number, read_summary, run_locust
from tests.support.stack import StackUrls

pytestmark = [pytest.mark.load, pytest.mark.timeout(900)]


def test_steady_load_meets_latency_and_error_budget(stack: StackUrls) -> None:
    users = int(env_number("LOAD_USERS", 20))
    duration = int(env_number("LOAD_DURATION", 60))
    prefix = run_locust(
        "load",
        stack.gateway,
        [
            "-f",
            str(PERF_DIR / "locustfile.py"),
            "--users",
            str(users),
            "--spawn-rate",
            str(max(1, users // 5)),
            "--run-time",
            f"{duration}s",
        ],
    )
    summary = read_summary(prefix)
    (REPORTS / "load-summary.json").write_text(json.dumps(summary.__dict__, indent=2))

    assert summary.requests > 0
    assert summary.failure_ratio <= env_number("LOAD_MAX_FAILURE_RATIO", 0.01), summary
    assert summary.p95_ms <= env_number("LOAD_P95_MS", 500), summary
    assert summary.rps >= env_number("LOAD_MIN_RPS", 10), summary
