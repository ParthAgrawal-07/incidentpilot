"""Real HTTP between real uvicorn processes: inject error_rate and see 5xx at the gateway."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator

import httpx
import pytest

pytestmark = pytest.mark.integration

SERVICES = ("gateway", "orders", "payments", "inventory")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_healthy(url: str, timeout_s: float = 20) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    pytest.fail(f"{url} did not become healthy")


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    ports = {name: _free_port() for name in SERVICES}
    urls = {name: f"http://127.0.0.1:{port}" for name, port in ports.items()}
    env = {
        **os.environ,
        "ORDERS_URL": urls["orders"],
        "PAYMENTS_URL": urls["payments"],
        "INVENTORY_URL": urls["inventory"],
        "DEMO_LOG_LEVEL": "WARNING",
    }
    procs = [
        subprocess.Popen(  # noqa: S603 - fixed argv, our own modules
            [
                sys.executable,
                "-m",
                "uvicorn",
                f"demo.services.{name}:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            env=env,
        )
        for name, port in ports.items()
    ]
    try:
        for url in urls.values():
            _wait_healthy(url)
        yield urls
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            proc.wait(timeout=10)


def test_error_rate_on_payments_surfaces_as_5xx_at_gateway(urls: dict[str, str]) -> None:
    assert httpx.get(f"{urls['gateway']}/checkout", timeout=5).status_code == 200

    injected = httpx.post(
        f"{urls['payments']}/inject-fault",
        json={"type": "error_rate", "params": {"rate": 1.0}, "duration_s": 60},
        timeout=5,
    )
    assert injected.status_code == 200

    statuses = [httpx.get(f"{urls['gateway']}/checkout", timeout=5).status_code for _ in range(5)]
    assert all(status >= 500 for status in statuses)
    payments_metrics = httpx.get(f"{urls['payments']}/metrics", timeout=5).text
    assert (
        'http_errors_total{method="POST",route="/charge",service="payments",status="500"} 5.0'
        in (payments_metrics)
    )

    httpx.post(f"{urls['payments']}/clear-faults", timeout=5)
    assert httpx.get(f"{urls['gateway']}/checkout", timeout=5).status_code == 200
