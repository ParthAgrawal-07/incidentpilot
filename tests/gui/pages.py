"""Page objects for the web UIs in the stack (Grafana, Prometheus, Alertmanager).

Tests talk to pages through these classes, so a UI change means editing one locator here
instead of every test (Page Object pattern).
"""

from __future__ import annotations

from playwright.sync_api import Locator, Page, expect


class GrafanaDashboardPage:
    """One generated demo dashboard, opened by its uid."""

    def __init__(self, page: Page, base_url: str) -> None:
        self.page = page
        self.base_url = base_url

    def open(self, uid: str, last: str = "15m") -> GrafanaDashboardPage:
        self.page.goto(f"{self.base_url}/d/{uid}?orgId=1&from=now-{last}&to=now&kiosk")
        expect(self.panels.first).to_be_visible(timeout=30_000)
        return self

    @property
    def panels(self) -> Locator:
        return self.page.locator("[data-viz-panel-key], [data-panelid]")

    def panel(self, title: str) -> Locator:
        return self.page.get_by_test_id(f"data-testid Panel header {title}")

    def error_badges(self) -> Locator:
        return self.page.get_by_test_id("data-testid Panel status error")


class PrometheusTargetsPage:
    def __init__(self, page: Page, base_url: str) -> None:
        self.page = page
        self.base_url = base_url

    def open(self) -> PrometheusTargetsPage:
        self.page.goto(f"{self.base_url}/targets")
        return self

    def pool_health(self, up: int, total: int) -> Locator:
        """The "N / M up" summary Prometheus shows above each scrape pool."""
        return self.page.get_by_text(f"{up} / {total} up", exact=True)

    def endpoint(self, url: str) -> Locator:
        return self.page.get_by_text(url, exact=True)


class AlertmanagerPage:
    def __init__(self, page: Page, base_url: str) -> None:
        self.page = page
        self.base_url = base_url

    def open_status(self) -> AlertmanagerPage:
        self.page.goto(f"{self.base_url}/#/status")
        return self
