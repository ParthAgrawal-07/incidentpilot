"""System tests run against the whole stack started by `make up` (demo + observability)."""

from collections.abc import Iterator

import httpx
import pytest

from tests.support.stack import StackUrls, stack_is_up


@pytest.fixture(scope="session")
def stack() -> StackUrls:
    urls = StackUrls.from_env()
    if not stack_is_up(urls):
        pytest.fail("the stack is not running: start it with `make up` first")
    return urls


@pytest.fixture
def http() -> Iterator[httpx.Client]:
    with httpx.Client(timeout=10) as client:
        yield client


@pytest.fixture(autouse=True)
def _no_faults_left_behind(stack: StackUrls, http: httpx.Client) -> Iterator[None]:
    """Every system test starts and ends with a healthy, fault-free stack."""
    for base in stack.demo_services().values():
        http.post(f"{base}/clear-faults")
    yield
    for base in stack.demo_services().values():
        http.post(f"{base}/clear-faults")
