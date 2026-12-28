"""Locust traffic model for IncidentPilot's own API: what the site asks for while people read.

Used by tests/perf/test_api_load.py. It only reads, so it starts no run and calls no model.
"""

from __future__ import annotations

import os
import random

from locust import HttpUser, between, task

RUNS = [run for run in os.getenv("LOAD_API_RUNS", "").split(",") if run]


class Reader(HttpUser):
    """Opens investigations, and has the front page open, which asks how the demo is going."""

    wait_time = between(0.5, 1.5)

    @task(5)
    def open_run(self) -> None:
        run = random.choice(RUNS)
        self.client.get(f"/v1/runs/{run}", name="/v1/runs/[id]")
        self.client.get(f"/v1/runs/{run}/report", name="/v1/runs/[id]/report")

    @task(4)
    def watch_the_demo(self) -> None:
        self.client.get("/v1/demo", name="/v1/demo")

    @task(1)
    def follow_events(self) -> None:
        # The run is over, so the stream says so and ends.
        self.client.get(f"/v1/runs/{random.choice(RUNS)}/events", name="/v1/runs/[id]/events")

    @task(1)
    def full_report(self) -> None:
        self.client.get(f"/v1/runs/{random.choice(RUNS)}/report.md", name="/v1/runs/[id]/report.md")
