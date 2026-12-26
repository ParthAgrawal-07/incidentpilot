"""Several API processes behind a load balancer on the one VM (ADR-0056)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[2]


class ComposeLoader(yaml.SafeLoader):
    """Knows the tags with which one Compose file changes an earlier one."""


def _sequence(loader: yaml.SafeLoader, node: yaml.Node) -> list[Any]:
    assert isinstance(node, yaml.SequenceNode)
    return list(loader.construct_sequence(node, deep=True))


ComposeLoader.add_constructor("!reset", _sequence)
ComposeLoader.add_constructor("!override", _sequence)


def _services(name: str) -> dict[str, Any]:
    services = yaml.load((ROOT / name).read_text(), Loader=ComposeLoader)["services"]  # noqa: S506
    assert isinstance(services, dict)
    return services


@pytest.fixture(scope="module")
def balanced() -> dict[str, Any]:
    return _services("compose.balanced.yaml")


def _command(target: str, *variables: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["make", "--dry-run", target, *variables],  # noqa: S607
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    return " ".join(done.stdout.split())


def test_the_balancer_takes_over_the_apis_only_port(balanced: dict[str, Any]) -> None:
    deploy = _services("compose.deploy.yaml")
    assert balanced["api"] == {"ports": []}
    assert balanced["balancer"]["ports"] == deploy["api"]["ports"]
    assert balanced["balancer"]["logging"] == deploy["api"]["logging"]
    assert balanced["balancer"]["mem_limit"]


def test_the_balancer_asks_for_every_copy_and_retries_only_unsent_requests() -> None:
    caddyfile = (ROOT / "Caddyfile.balanced").read_text()
    assert "name api" in caddyfile
    assert "port 8800" in caddyfile
    assert "lb_try_duration" in caddyfile
    # Caddy repeats a request that a copy already took only when told to; a POST must not be.
    assert "lb_retry_match" not in caddyfile


def test_apis_adds_copies_and_the_balancer() -> None:
    command = _command("deploy-up", "APIS=2", "PUBLIC=1")
    assert "-f compose.public.yaml -f compose.balanced.yaml up" in command
    assert "--scale api=2" in command
    assert "API_UPSTREAM=balancer:8800" in command
    public = _services("compose.public.yaml")["proxy"]
    assert public["environment"]["API_UPSTREAM"] == "${API_UPSTREAM:-api:8800}"


@pytest.mark.parametrize("apis", ["", "0", "1"])
def test_one_api_needs_no_balancer(apis: str) -> None:
    command = _command("deploy-up", f"APIS={apis}")
    assert "balance" not in command
    assert "--scale api" not in command
