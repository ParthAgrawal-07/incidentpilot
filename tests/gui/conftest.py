"""GUI tests drive a real Chromium (Playwright) against the web UIs of the running stack."""

import httpx
import pytest

from tests.support.stack import StackUrls, stack_is_up, wait_until

DEMO_SERVICES = ("gateway", "orders", "payments", "inventory")


@pytest.fixture(scope="session")
def stack() -> StackUrls:
    urls = StackUrls.from_env()
    if not stack_is_up(urls):
        pytest.fail("the stack is not running: start it with `make up` first")
    return urls


@pytest.fixture(scope="session")
def traffic(stack: StackUrls) -> None:
    """Send a little traffic and wait until Prometheus has it, so panels have data."""
    with httpx.Client(timeout=10) as http:
        for _ in range(20):
            http.get(f"{stack.gateway}/checkout")

        def scraped() -> bool:
            body = http.get(
                f"{stack.prometheus}/api/v1/query",
                params={"query": 'sum(rate(http_requests_total{job="demo"}[1m]))'},
            ).json()
            result = body["data"]["result"]
            return bool(result) and float(result[0]["value"][1]) > 0

        wait_until(scraped, timeout_s=90, what="Prometheus to see demo traffic")


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, object]) -> dict[str, object]:
    return {**browser_context_args, "viewport": {"width": 1600, "height": 1000}}
