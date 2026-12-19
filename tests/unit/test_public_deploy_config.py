"""Structural checks of the public, read-only side of the deploy (ADR-0035)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from incidentpilot.api.app import DEMO_VISITOR, UI_FILES, UI_HEADERS, create_app
from incidentpilot.api.demo import PRESETS

ROOT = Path(__file__).parents[2]
CADDYFILE = (ROOT / "Caddyfile").read_text()
RUN = f"/v1/runs/{uuid4()}"
AUTH = ("signup", "confirm", "resend", "login", "logout", "forgot", "reset")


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


def _routes(method: str) -> set[str]:
    """Every fixed path the proxy lets through with this method."""
    matchers = re.findall(r"^\t@\w+ \{(.*?)\n\t\}", CADDYFILE, re.DOTALL | re.MULTILINE)
    assert len(matchers) == CADDYFILE.count("reverse_proxy")
    held = [m for m in matchers if re.search(rf"^\s*method {method}$", m, re.MULTILINE)]
    return {
        path
        for m in held
        for line in re.findall(r"^\s*path (.+)$", m, re.M)
        for path in line.split()
    }


def test_the_proxy_lets_through_the_listed_routes_and_nothing_else() -> None:
    methods = set(re.findall(r"^\s*method (.+)$", CADDYFILE, re.MULTILINE))
    assert methods == {"GET", "POST"}
    assert _routes("GET") == {"/v1/demo", "/v1/account", "/v1/account/runs", "/healthz"}
    auth = {f"/v1/auth/{name}" for name in AUTH}
    assert _routes("POST") == {"/v1/demo/runs", "/v1/account/delete"} | auth
    known = set(create_app().openapi()["paths"])
    assert _routes("GET") | _routes("POST") <= known
    assert CADDYFILE.count("max_size") == 2
    assert CADDYFILE.count(f"header_up {DEMO_VISITOR} ") == 2
    assert "respond 404" in CADDYFILE


def test_vercel_serves_the_run_page_with_the_api_headers() -> None:
    config = _vercel()
    assert config["buildCommand"] == "sh web/build.sh"
    build = (ROOT / "web/build.sh").read_text()
    for name in ("index.html", *UI_FILES):
        assert f'"$ui/{name}"' in build
    headers = {item["key"]: item["value"] for item in config["headers"][0]["headers"]}
    for name in ("X-Content-Type-Options", "Referrer-Policy"):
        assert headers[name] == UI_HEADERS[name]
    policy = UI_HEADERS["Content-Security-Policy"] + "; font-src 'self'"
    assert headers["Content-Security-Policy"] == policy


def test_the_launch_page_offers_exactly_the_demo_presets() -> None:
    page = (ROOT / "web/index.html").read_text(encoding="utf-8")
    offered = re.findall(r'name="preset" value="([^"]+)" data-service="([^"]+)"', page)
    assert offered == [(preset.id, preset.service) for preset in PRESETS.values()]
    examples = ROOT / "web/examples"
    assert set(json.loads((examples / "answers.json").read_text())) == set(PRESETS)
    for example in json.loads((examples / "index.json").read_text(encoding="utf-8")):
        saved = json.loads((examples / f"{example['id']}.json").read_text(encoding="utf-8"))
        assert example["id"] in PRESETS
        cause = saved["report"]["root_cause"]
        assert example["finding"] == (cause and cause["claim"])
        assert example["verdict"]


def test_vercel_forwards_only_the_public_routes_over_https() -> None:
    external = [r for r in _vercel()["rewrites"] if "://" in r["destination"]]
    assert {r["source"] for r in external} == {
        "/v1/runs/:path*",
        "/v1/demo",
        "/v1/demo/runs",
        "/v1/account",
        "/v1/account/:path*",
        "/v1/auth/:path*",
    }
    assert all(r["destination"].startswith("https://") for r in external)


def test_every_picture_and_page_the_site_links_to_exists() -> None:
    pages = {"/", "/signin", "/history"}
    for name in ("index", "signin", "history"):
        html = (ROOT / f"web/{name}.html").read_text(encoding="utf-8")
        ids = set(re.findall(r'id="([^"]+)"', (ROOT / "web/index.html").read_text("utf-8")))
        for link in re.findall(r'(?:src|srcset|href)="(/[^"]*|#[^"]+)"', html):
            path, _, anchor = link.partition("#")
            assert path in pages | {""} or (ROOT / "web" / path.lstrip("/")).is_file(), link
            if path in ("", "/") and anchor:
                assert anchor in ids, link
