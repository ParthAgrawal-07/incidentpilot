"""Property-based tests: the default plan is always a valid graph within the step budget."""

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.plan import build_graph, default_plan

pytestmark = pytest.mark.property

names = st.from_regex(r"[a-z][a-z0-9-]{0,10}", fullmatch=True)


@st.composite
def catalogs(draw: st.DrawFn) -> ServiceCatalog:
    """Random catalogs where each service may call any service listed before it."""
    service_names = draw(st.lists(names, unique=True, max_size=8))
    services = []
    for i, name in enumerate(service_names):
        deps = draw(st.lists(st.sampled_from(service_names[:i]), unique=True)) if i else []
        services.append(ServiceInfo(name=name, depends_on=tuple(deps)))
    return ServiceCatalog(services=tuple(services))


@given(
    catalog=catalogs(),
    service=names | st.text(min_size=1, max_size=30),
    max_steps=st.integers(min_value=1, max_value=20),
    pick_catalogued=st.booleans(),
)
def test_default_plan_always_builds(
    catalog: ServiceCatalog, service: str, max_steps: int, pick_catalogued: bool
) -> None:
    if pick_catalogued and catalog.names:
        service = catalog.names[0]
    alert = Alert(
        name="Alert",
        service=service,
        severity=Severity.WARNING,
        starts_at=datetime(2026, 12, 15, tzinfo=UTC),
    )
    plan = default_plan(alert, catalog, max_steps)
    graph = build_graph(plan, alert, catalog, max_steps)
    assert 1 <= len(graph.steps) <= max_steps
    assert len(graph.steps) == min(max_steps, 3 + 2 * len(catalog.dependencies(service)))
    assert graph.steps[0].action == "metrics_agent"
    assert graph.steps[0].inputs["service"] == service
