"""Shared fixtures and test-level marking.

Unit tests use fakes and in-memory adapters only: no network, no LLM. Each test is marked
with its level from the folder it lives in, so `pytest -m <level>` selects a whole level
(docs/testing.md has the full map).
"""

import importlib.util
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

from incidentpilot.adapters.clock import FixedClock
from incidentpilot.adapters.memory import InMemoryIncidentRepository
from incidentpilot.domain.models import Alert, Severity

pytest_plugins = ["tests.support.demo_fixtures", "tests.support.no_live_llm"]

# GUI tests need the optional `gui` dependency group (Playwright). Skip collecting them in
# environments that only installed the default groups, instead of failing on the import.
collect_ignore_glob = [] if importlib.util.find_spec("playwright") else ["gui/*", "site/*"]

FROZEN_NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
TESTS_ROOT = Path(__file__).parent

# Hypothesis profiles: "dev" by default, "ci" is derandomised and deeper, "mutation" is
# shallow so each of the many mutant runs stays fast. Pick one with HYPOTHESIS_PROFILE.
settings.register_profile("dev", max_examples=100)
settings.register_profile(
    "ci", max_examples=300, derandomize=True, suppress_health_check=[HealthCheck.too_slow]
)
settings.register_profile("mutation", max_examples=25, derandomize=True)
settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "dev"))

# Folder -> markers added to every test collected from it.
FOLDER_MARKERS: dict[str, tuple[str, ...]] = {
    "unit": ("unit",),
    "blackbox": ("unit", "blackbox"),
    "whitebox": ("unit", "whitebox"),
    "demo": ("unit",),
    "benchmark": ("unit",),
    "observability": ("unit",),
    "adversarial": ("unit",),
    "integration": ("integration",),
    "system": ("system",),
    "gui": ("gui",),
    "site": ("site",),
    "live": ("live",),
}
LEVELS = frozenset(
    {"unit", "integration", "system", "gui", "site", "load", "load_api", "stress", "live"}
)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Add folder markers; an explicit level marker on the test (e.g. integration) wins."""
    for item in items:
        folder = Path(item.path).relative_to(TESTS_ROOT).parts[0]
        explicit_levels = {m.name for m in item.iter_markers()} & LEVELS
        for name in FOLDER_MARKERS.get(folder, ()):
            if name in LEVELS and explicit_levels:
                continue
            item.add_marker(name)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(FROZEN_NOW)


@pytest.fixture
def repository() -> InMemoryIncidentRepository:
    return InMemoryIncidentRepository()


@pytest.fixture
def alert() -> Alert:
    return Alert(
        name="HighErrorRate",
        service="orders",
        severity=Severity.CRITICAL,
        summary="5xx rate above 5% for 2 minutes",
        labels={"team": "demo"},
        starts_at=FROZEN_NOW,
    )
