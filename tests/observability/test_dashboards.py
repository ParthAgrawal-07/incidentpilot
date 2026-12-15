import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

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


@pytest.mark.parametrize("service", gen.SERVICES)
def test_committed_dashboard_matches_generator(service: str) -> None:
    committed = (ROOT / "observability/grafana/dashboards" / f"{service}.json").read_text()
    assert committed == gen.render(service), "run `make dashboards` and commit the result"


@pytest.mark.parametrize("service", gen.SERVICES)
def test_every_panel_queries_only_its_own_service(service: str) -> None:
    dashboard = json.loads(gen.render(service))
    for panel in dashboard["panels"]:
        for target in panel["targets"]:
            assert f'service="{service}"' in target["expr"], panel["title"]


def test_one_dashboard_per_demo_service() -> None:
    files = sorted(p.stem for p in (ROOT / "observability/grafana/dashboards").glob("*.json"))
    assert files == sorted(gen.SERVICES)
