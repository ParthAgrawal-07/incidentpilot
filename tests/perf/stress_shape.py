"""Locust load shape for the stress test: a staircase of users past the demo's capacity.

Every STRESS_STEP_S seconds add STRESS_STEP_USERS users, until STRESS_MAX_USERS.
Pass it to Locust together with the traffic model:
    locust -f tests/perf/locustfile.py,tests/perf/stress_shape.py --headless ...
"""

from __future__ import annotations

import os

from locust import LoadTestShape


class StepRampShape(LoadTestShape):
    def __init__(self) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.step_users = int(os.getenv("STRESS_STEP_USERS", "25"))
        self.step_s = int(os.getenv("STRESS_STEP_S", "20"))
        self.max_users = int(os.getenv("STRESS_MAX_USERS", "200"))

    def tick(self) -> tuple[int, float] | None:
        run_time: float = self.get_run_time()  # type: ignore[no-untyped-call]
        step = int(run_time // self.step_s) + 1
        users = step * self.step_users
        if users > self.max_users:
            return None
        return users, float(self.step_users)
