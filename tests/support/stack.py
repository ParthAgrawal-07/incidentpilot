"""Where the running stack lives. Override any URL with an environment variable."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class StackUrls:
    gateway: str
    orders: str
    payments: str
    inventory: str
    prometheus: str
    loki: str
    alertmanager: str
    grafana: str
    alert_sink: str

    @classmethod
    def from_env(cls) -> StackUrls:
        def url(name: str, default: str) -> str:
            return os.getenv(name, default).rstrip("/")

        return cls(
            gateway=url("GATEWAY", "http://localhost:8080"),
            orders=url("ORDERS", "http://localhost:8081"),
            payments=url("PAYMENTS", "http://localhost:8082"),
            inventory=url("INVENTORY", "http://localhost:8083"),
            prometheus=url("PROM", "http://localhost:9090"),
            loki=url("LOKI", "http://localhost:3100"),
            alertmanager=url("ALERTMANAGER", "http://localhost:9093"),
            grafana=url("GRAFANA", "http://localhost:3000"),
            alert_sink=url("SINK", "http://localhost:9000"),
        )

    def demo_services(self) -> dict[str, str]:
        return {
            "gateway": self.gateway,
            "orders": self.orders,
            "payments": self.payments,
            "inventory": self.inventory,
        }


def wait_until(check: Callable[[], bool], timeout_s: float, what: str, every_s: float = 1) -> None:
    """Poll `check` until it returns True; raise AssertionError naming `what` on timeout."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except httpx.HTTPError:
            pass
        time.sleep(every_s)
    raise AssertionError(f"timed out after {timeout_s:.0f}s waiting for: {what}")


def stack_is_up(urls: StackUrls) -> bool:
    try:
        return all(
            httpx.get(f"{base}/health", timeout=2).status_code == 200
            for base in urls.demo_services().values()
        )
    except httpx.HTTPError:
        return False
