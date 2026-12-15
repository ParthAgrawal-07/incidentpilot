"""Real adapters for the runner: HTTP to the services and alert sink, Docker Compose, git."""

from __future__ import annotations

import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from benchmark.catalog import FaultStep

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVICE_PORTS = {"gateway": 8080, "orders": 8081, "payments": 8082, "inventory": 8083}
DEMO_ALERTS = {"ServiceDown", "HighErrorRate", "HighLatency", "MemoryGrowth"}


def _run(*args: str) -> None:
    subprocess.run(args, cwd=REPO_ROOT, check=True)


@dataclass
class ComposeStack:
    """The stack started by ``make up`` on this machine."""

    host: str = "localhost"
    prometheus_url: str = "http://localhost:9090"
    sink_url: str = "http://localhost:9000"
    client: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=10.0))

    def _service_url(self, service: str) -> str:
        return f"http://{self.host}:{SERVICE_PORTS[service]}"

    def demo_alerts_active(self) -> list[str]:
        response = self.client.get(f"{self.prometheus_url}/api/v1/alerts")
        response.raise_for_status()
        alerts: list[dict[str, Any]] = response.json()["data"]["alerts"]
        return [
            a["labels"]["alertname"] for a in alerts if a["labels"].get("alertname") in DEMO_ALERTS
        ]

    def clear_alerts(self) -> None:
        self.client.delete(f"{self.sink_url}/alerts").raise_for_status()

    def received_alerts(self) -> list[dict[str, Any]]:
        response = self.client.get(f"{self.sink_url}/alerts")
        response.raise_for_status()
        entries: list[dict[str, Any]] = response.json()
        return entries

    def inject_fault(self, step: FaultStep, duration_s: float) -> None:
        body = {"type": step.type.value, "params": step.params, "duration_s": duration_s}
        self.client.post(
            f"{self._service_url(step.service)}/inject-fault", json=body
        ).raise_for_status()

    def clear_faults(self) -> None:
        for service in SERVICE_PORTS:
            with suppress(httpx.HTTPError):  # a stopped service has no faults to clear
                self.client.post(f"{self._service_url(service)}/clear-faults")

    def apply_patch(self, patch: Path) -> None:
        _run("git", "apply", "--check", str(patch))
        _run("git", "apply", str(patch))

    def revert_patch(self, patch: Path) -> None:
        _run("git", "apply", "--reverse", str(patch))

    def rebuild(self, service: str) -> None:
        _run("docker", "compose", "up", "--detach", "--build", "--wait", service)

    def stop_service(self, service: str) -> None:
        _run("docker", "compose", "stop", service)

    def start_service(self, service: str) -> None:
        _run("docker", "compose", "start", service)
        _run("docker", "compose", "up", "--detach", "--wait", service)


@dataclass
class LoadgenProcess:
    """Runs ``demo.loadgen`` in a child process for as long as a scenario needs traffic."""

    rps: float = 5.0
    max_duration_s: float = 1800.0
    _process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        if self._process is None:
            self._process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "demo.loadgen",
                    "--rps",
                    str(self.rps),
                    "--duration",
                    str(self.max_duration_s),
                ],
                cwd=REPO_ROOT,
                stdout=subprocess.DEVNULL,
            )

    def stop(self) -> None:
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._process.kill()
            self._process = None
