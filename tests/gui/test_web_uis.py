"""GUI tests: what an on-call engineer sees in the browser.

Checks that every generated Grafana dashboard renders all its panels without errors and
shows live data, and that the Prometheus and Alertmanager UIs show the demo setup.
Screenshots and traces of failures land in test-results/ (uploaded by CI).
"""

import pytest
from playwright.sync_api import Page, expect

from tests.gui.conftest import DEMO_SERVICES
from tests.gui.pages import AlertmanagerPage, GrafanaDashboardPage, PrometheusTargetsPage
from tests.support.stack import StackUrls
from tools.gen_dashboards import build_dashboard


@pytest.mark.parametrize("service", DEMO_SERVICES)
def test_dashboard_renders_every_panel_without_errors(
    page: Page, stack: StackUrls, traffic: None, service: str
) -> None:
    expected_titles = [p["title"] for p in build_dashboard(service)["panels"]]
    dashboard = GrafanaDashboardPage(page, stack.grafana).open(f"demo-{service}")
    for title in expected_titles:
        expect(dashboard.panel(title)).to_be_visible(timeout=30_000)
    expect(dashboard.error_badges()).to_have_count(0)


def test_gateway_request_rate_panel_shows_live_data(
    page: Page, stack: StackUrls, traffic: None
) -> None:
    dashboard = GrafanaDashboardPage(page, stack.grafana).open("demo-gateway")
    panel = dashboard.panel("Requests per second by status")
    expect(panel).to_be_visible(timeout=30_000)
    expect(panel.get_by_text("No data", exact=True)).to_have_count(0, timeout=30_000)


def test_grafana_lists_all_demo_dashboards(page: Page, stack: StackUrls) -> None:
    page.goto(f"{stack.grafana}/dashboards?query=Demo")
    for service in DEMO_SERVICES:
        expect(page.get_by_text(f"Demo / {service}", exact=True).first).to_be_visible(
            timeout=30_000
        )


def test_prometheus_targets_page_shows_demo_job(page: Page, stack: StackUrls) -> None:
    targets = PrometheusTargetsPage(page, stack.prometheus).open()
    expect(targets.pool_health(up=4, total=4)).to_be_visible(timeout=60_000)
    for service in DEMO_SERVICES:
        expect(targets.endpoint(f"http://{service}:8000/metrics")).to_be_visible()


def test_alertmanager_ui_shows_incidentpilot_receiver(page: Page, stack: StackUrls) -> None:
    AlertmanagerPage(page, stack.alertmanager).open_status()
    expect(page.get_by_text("receiver: incidentpilot", exact=False).first).to_be_visible(
        timeout=30_000
    )
