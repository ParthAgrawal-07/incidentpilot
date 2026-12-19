"""Structural checks of the public, read-only side of the deploy (ADR-0035)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from incidentpilot.api.app import DEMO_VISITOR, UI_FILES, UI_HEADERS

ROOT = Path(__file__).parents[2]
CADDYFILE = (ROOT / "Caddyfile").read_text()
RUN = f"/v1/runs/{uuid4()}"


def _vercel() -> dict[str, Any]:
    config = json.loads((ROOT / "vercel.json").read_text())
    assert isinstance(config, dict)
    return config


def _run_paths() -> re.Pattern[str]:
    match = re.search(r"path_regexp (\S+)", CADDYFILE)
    assert match
    return re.compile(match.group(1))


def test_only_the_proxy_is_public() -> None:
    services = yaml.safe_load((ROOT / "compose.public.yaml").read_text())["services"]
    assert set(services) == {"api", "proxy"}
    assert "ports" not in services["api"]
    assert services["proxy"]["ports"] == ["80:80", "443:443"]
    assert services["proxy"]["environment"]["PUBLIC_HOST"].startswith("${PUBLIC_HOST:?")


@pytest.mark.parametrize("path", [RUN, f"{RUN}/report", f"{RUN}/report.md", f"{RUN}/events"])
def test_proxy_serves_the_read_only_run_routes(path: str) -> None:
    assert _run_paths().search(path)


@pytest.mark.parametrize(
    "path",
    [
        "/v1/runs",
        "/v1/runs/",
        f"{RUN}/approve",
        f"{RUN}/reject",
        f"{RUN}/report/more",
        "/v1/webhooks/alertmanager",
        "/metrics",
        "/docs",
        "/openapi.json",
    ],
)
def test_proxy_hides_everything_else(path: str) -> None:
    assert not _run_paths().search(path)


def test_proxy_only_lets_reads_and_the_demo_through() -> None:
    matchers = re.findall(r"^\t@\w+ \{(.*?)\n\t\}", CADDYFILE, re.DOTALL | re.MULTILINE)
    posts = [m for m in matchers if re.search(r"^\s*method POST$", m, re.MULTILINE)]
    gets = [m for m in matchers if re.search(r"^\s*method GET$", m, re.MULTILINE)]
    assert len(matchers) == len(gets) + len(posts) == CADDYFILE.count("reverse_proxy")
    assert [m.split("path ")[1].strip() for m in posts] == ["/v1/demo/runs"]
    assert "max_size 1KB" in CADDYFILE
    assert f"header_up {DEMO_VISITOR} " in CADDYFILE
    assert "respond 404" in CADDYFILE


def test_vercel_serves_the_run_page_with_the_api_headers() -> None:
    config = _vercel()
    for name in ("index.html", *UI_FILES):
        assert f"src/incidentpilot/api/ui/{name}" in config["buildCommand"]
    headers = {item["key"]: item["value"] for item in config["headers"][0]["headers"]}
    for name in ("Content-Security-Policy", "X-Content-Type-Options", "Referrer-Policy"):
        assert headers[name] == UI_HEADERS[name]


def test_vercel_forwards_only_run_reads_and_the_demo_over_https() -> None:
    external = [r for r in _vercel()["rewrites"] if "://" in r["destination"]]
    assert {r["source"] for r in external} == {"/v1/runs/:path*", "/v1/demo", "/v1/demo/runs"}
    assert all(r["destination"].startswith("https://") for r in external)
