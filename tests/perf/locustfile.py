"""Locust traffic model for the demo shop: what a shopper does at the gateway.

Used by tests/perf/test_load.py (steady expected traffic) and, together with
stress_shape.py, by test_stress.py (a stepped ramp past capacity). Run by hand with:
    uv run --group perf locust -f tests/perf/locustfile.py --host http://localhost:8080
"""

from __future__ import annotations

import random

from locust import HttpUser, between, task

ITEMS = ("widget", "gizmo", "doohickey")


class Shopper(HttpUser):
    """Mostly checks out, sometimes asks the gateway for health like a load balancer would."""

    wait_time = between(0.2, 1.0)

    @task(10)
    def checkout(self) -> None:
        params = {"item": random.choice(ITEMS), "qty": random.randint(1, 3)}
        with self.client.get(
            "/checkout", params=params, name="/checkout", catch_response=True
        ) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")

    @task(1)
    def health(self) -> None:
        self.client.get("/health", name="/health")
