import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from incidentpilot.api.telemetry import RequestMetrics

ROOT = Path(__file__).parents[2]


def _load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "gen_dashboards", ROOT / "tools/gen_dashboards.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen = _load_generator()


@pytest.mark.parametrize("service", gen.DASHBOARDS)
def test_committed_dashboard_matches_generator(service: str) -> None:
    committed = (ROOT / "observability/grafana/dashboards" / f"{service}.json").read_text()
    assert committed == gen.render(service), "run `make dashboards` and commit the result"


@pytest.mark.parametrize("service", gen.SERVICES)
def test_every_panel_queries_only_its_own_service(service: str) -> None:
    dashboard = json.loads(gen.render(service))
    for panel in dashboard["panels"]:
        for target in panel["targets"]:
            assert f'service="{service}"' in target["expr"], panel["title"]


def test_one_dashboard_per_demo_service_and_one_for_the_api() -> None:
    files = sorted(p.stem for p in (ROOT / "observability/grafana/dashboards").glob("*.json"))
    assert files == sorted(gen.DASHBOARDS)


def test_the_api_dashboard_reads_the_metric_the_api_exports() -> None:
    text = RequestMetrics().text()
    dashboard = json.loads(gen.render(gen.API_DASHBOARD))
    exprs = [t["expr"] for panel in dashboard["panels"] for t in panel["targets"]]
    assert "# TYPE incidentpilot_http_request_duration_seconds histogram" in text
    assert sum("incidentpilot_http_request_duration_seconds_" in e for e in exprs) == 5
    rules = (ROOT / "observability/prometheus/rules/incidentpilot-alerts.yml").read_text()
    assert "incidentpilot_http_request_duration_seconds_bucket" in rules
    assert "record: incidentpilot:http_request_duration_seconds:p95" in rules


def test_alerts_about_incidentpilot_itself_start_no_investigation() -> None:
    """The webhook ignores alerts without a service label."""
    path = ROOT / "observability/prometheus/rules/incidentpilot-alerts.yml"
    rules = yaml.safe_load(path.read_text())["groups"][0]["rules"]
    alerts = [r for r in rules if "alert" in r]
    assert [a["alert"] for a in alerts] == ["ApiSlow", "ApiErrors"]
    assert all("service" not in a["labels"] and "service" not in a["expr"] for a in alerts)
