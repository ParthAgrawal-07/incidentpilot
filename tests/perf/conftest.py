"""Run Locust headless as a subprocess and read its CSV results.

Locust uses gevent, which must not monkey-patch the pytest process, so each run is its own
process. Thresholds come from environment variables so CI and laptops can differ.
"""

from __future__ import annotations

import csv
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.stack import StackUrls, stack_is_up

PERF_DIR = Path(__file__).parent
REPORTS = Path(os.getenv("PERF_REPORTS_DIR", "reports/perf"))


@dataclass(frozen=True)
class LocustSummary:
    """The "Aggregated" row of Locust's <prefix>_stats.csv."""

    requests: int
    failures: int
    rps: float
    p50_ms: float
    p95_ms: float
    p99_ms: float

    @property
    def failure_ratio(self) -> float:
        return self.failures / self.requests if self.requests else 1.0


@dataclass(frozen=True)
class HistoryRow:
    """One row of <prefix>_stats_history.csv (aggregated across endpoints)."""

    users: int
    rps: float
    failures_per_s: float
    p95_ms: float


def _float(value: str) -> float:
    return float(value) if value not in ("", "N/A") else 0.0


def read_summary(prefix: Path) -> LocustSummary:
    with Path(f"{prefix}_stats.csv").open(newline="") as handle:
        row = next(r for r in csv.DictReader(handle) if r["Name"] == "Aggregated")
    return LocustSummary(
        requests=int(row["Request Count"]),
        failures=int(row["Failure Count"]),
        rps=_float(row["Requests/s"]),
        p50_ms=_float(row["50%"]),
        p95_ms=_float(row["95%"]),
        p99_ms=_float(row["99%"]),
    )


def read_history(prefix: Path) -> list[HistoryRow]:
    with Path(f"{prefix}_stats_history.csv").open(newline="") as handle:
        return [
            HistoryRow(
                users=int(r["User Count"]),
                rps=_float(r["Requests/s"]),
                failures_per_s=_float(r["Failures/s"]),
                p95_ms=_float(r["95%"]),
            )
            for r in csv.DictReader(handle)
            if r["Name"] == "Aggregated"
        ]


def run_locust(name: str, host: str, extra: list[str], env: dict[str, str] | None = None) -> Path:
    """Run Locust headless; return the CSV prefix. Fails the test if Locust itself crashes."""
    REPORTS.mkdir(parents=True, exist_ok=True)
    prefix = REPORTS / name
    command = [
        sys.executable,
        "-m",
        "locust",
        "--headless",
        "--host",
        host,
        "--csv",
        str(prefix),
        "--csv-full-history",
        "--html",
        str(prefix) + ".html",
        "--only-summary",
        "--exit-code-on-error",
        "0",
        "--loglevel",
        "WARNING",
        *extra,
    ]
    completed = subprocess.run(  # noqa: S603 - fixed argv built above
        command, env={**os.environ, **(env or {})}, capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        pytest.fail(f"locust exited {completed.returncode}:\n{completed.stderr[-3000:]}")
    return prefix


def env_number(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


@pytest.fixture(scope="session")
def stack() -> StackUrls:
    urls = StackUrls.from_env()
    if not stack_is_up(urls):
        pytest.fail("the stack is not running: start it with `make up` first")
    return urls
