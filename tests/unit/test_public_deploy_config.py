"""Structural checks of the public, read-only side of the deploy (ADR-0035)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from incidentpilot.api.app import DEMO_VISITOR, create_app
from incidentpilot.api.demo import PRESETS
from incidentpilot.api.incidents import OWN
from incidentpilot.api.limits import PEER
from incidentpilot.domain.material import MAX_CALLS, MAX_CHANGES, MAX_LOGS, MAX_METRICS

ROOT = Path(__file__).parents[2]
CADDYFILE = (ROOT / "Caddyfile").read_text()
RUN = f"/v1/runs/{uuid4()}"
AUTH = ("signup", "confirm", "resend", "login", "logout", "forgot", "reset")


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
    read = {f"/v1/account{name}" for name in ("", "/runs", "/devices", "/plan")}
    assert _routes("GET") == {"/v1/demo", "/v1/site", "/healthz"} | read
    auth = {f"/v1/auth/{name}" for name in AUTH}
    factor = tuple(f"two-factor/{step}" for step in ("start", "finish", "stop"))
    lists = ("runs/remove", "runs/restore", "devices/remove", "devices/remove-others")
    account = {f"/v1/account/{name}" for name in ("delete", "incidents", *lists, *factor)}
    assert _routes("POST") == {"/v1/demo/runs"} | account | auth
    known = set(create_app().openapi()["paths"])
    assert _routes("GET") | _routes("POST") <= known
    assert CADDYFILE.count("max_size") == 3
    assert "respond 404" in CADDYFILE


def test_every_api_route_says_who_is_asking() -> None:
    """ADR-0050: the API limits callers by these two headers, and only the proxy sets them."""
    snippet = re.search(r"^\(caller\) \{(.*?)\n\}", CADDYFILE, re.DOTALL | re.MULTILINE)
    assert snippet
    assert f'header_up {DEMO_VISITOR} "{{header.X-Vercel-Forwarded-For}}"' in snippet.group(1)
    assert f'header_up {PEER} "{{remote_host}}"' in snippet.group(1)
    handles = re.findall(r"^\thandle @(\w+) \{(.*?)\n\t\}", CADDYFILE, re.DOTALL | re.MULTILINE)
    assert len(handles) == CADDYFILE.count("reverse_proxy")
    for name, body in handles:
        assert ("import caller" in body) == (name != "health"), name


def test_slow_connections_end_and_live_streams_do_not() -> None:
    options = CADDYFILE[: CADDYFILE.index("(caller)")]
    assert re.search(r"^\t+read_header 5s$", options, re.MULTILINE)
    # Go counts a read or write limit from the start of the request, so it would end every stream.
    assert not re.search(r"^\t+(read_body|write) ", options, re.MULTILINE)


def test_the_site_forwards_the_routes_the_proxy_serves() -> None:
    """All but the two that no browser asks for: the site's own server reads /v1/site."""
    config = (ROOT / "web/next.config.ts").read_text(encoding="utf-8")
    forwarded = re.findall(r'^  "(/v1/[^"]+)",$', config, re.MULTILINE)
    assert forwarded
    served = (_routes("GET") | _routes("POST") | {RUN, f"{RUN}/events"}) - {"/healthz", "/v1/site"}
    patterns = [route.replace("/:path*", "/.+") for route in forwarded]
    for path in served:
        assert any(re.fullmatch(p, path) for p in patterns), path


def test_the_site_offers_exactly_the_demo_presets() -> None:
    page = (ROOT / "web/src/lib/demo.ts").read_text(encoding="utf-8")
    offered = re.findall(r'id: "([^"]+)",\s+service: "([^"]+)"', page)
    assert offered == [(preset.id, preset.service) for preset in PRESETS.values()]
    examples = ROOT / "web/src/data/examples"
    assert set(json.loads((examples / "answers.json").read_text())) == set(PRESETS)
    for example in json.loads((examples / "index.json").read_text(encoding="utf-8")):
        saved = json.loads((examples / f"{example['id']}.json").read_text(encoding="utf-8"))
        assert example["id"] in PRESETS
        cause = saved["report"]["root_cause"]
        assert example["finding"] == (cause and cause["claim"])
        assert example["verdict"]


def test_the_form_for_own_incidents_has_the_limits_of_the_api() -> None:
    form = (ROOT / "web/src/lib/incident.ts").read_text(encoding="utf-8")
    limits = re.search(r"export const MOST = \{(.*?)\}", form)
    assert limits
    assert {name: int(most) for name, most in re.findall(r"(\w+): (\d+)", limits.group(1))} == {
        "logs": MAX_LOGS,
        "metrics": MAX_METRICS,
        "changes": MAX_CHANGES,
        "calls": MAX_CALLS,
    }
    demo = (ROOT / "web/src/lib/demo.ts").read_text(encoding="utf-8")
    assert f'OWN = {{ id: "{OWN}"' in demo
