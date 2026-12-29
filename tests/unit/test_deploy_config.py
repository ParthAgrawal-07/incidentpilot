"""Structural checks of the one-VM deploy (ADR-0020); CI's deploy job starts it for real."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from incidentpilot.api.app import create_app
from incidentpilot.api.server import DRAIN_S
from incidentpilot.config import ALL_OPTIMIZATIONS, Optimization, Settings
from incidentpilot.mcp_servers.observability.settings import ObservabilitySettings
from incidentpilot.mcp_servers.repo_runbook.settings import RepoSettings

ROOT = Path(__file__).parents[2]
BASE = (ROOT / "demo/docker-compose.yml", ROOT / "observability/docker-compose.yml")
DEPLOY = ROOT / "compose.deploy.yaml"
FIXES = ROOT / "compose.fixes.yaml"
APP_SERVICES = ("api", "worker")
REQUIRED_SECRETS = ("POSTGRES_PASSWORD", "INCIDENTPILOT_WEBHOOK_SECRET", "GRAFANA_ADMIN_PASSWORD")
# docs/deploy.md: an EC2 t4g.medium (4 GB) with 2 GB of swap. Limits are ceilings, so they may
# use swap; the idle deploy uses under 1 GB.
VM_MEMORY_MIB = 4 * 1024
SWAP_MIB = 2 * 1024
OS_HEADROOM_MIB = 512


class _ComposeLoader(yaml.SafeLoader):
    """Reads Compose's merge tags (!override, !reset) as plain values."""


def _plain(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


_ComposeLoader.add_constructor("!override", _plain)
_ComposeLoader.add_constructor("!reset", _plain)


def _services(path: Path) -> dict[str, dict[str, Any]]:
    data = yaml.load(path.read_text(), Loader=_ComposeLoader)  # noqa: S506 - SafeLoader subclass
    services = data["services"]
    assert isinstance(services, dict)
    return services


def _mib(limit: str) -> int:
    assert limit.endswith("m"), f"mem_limit {limit!r} must be in MiB"
    return int(limit.removesuffix("m"))


def _host(url: str) -> str:
    match = re.match(r"^[a-z+]+://(?:[^@/]*@)?([^:/]+)", url)
    assert match, url
    return match.group(1)


@pytest.fixture(scope="module")
def deploy() -> dict[str, dict[str, Any]]:
    return _services(DEPLOY)


@pytest.fixture(scope="module")
def fixes() -> dict[str, dict[str, Any]]:
    return _services(FIXES)


def test_every_published_port_stays_on_localhost(deploy: dict[str, dict[str, Any]]) -> None:
    for path in BASE:
        for name, service in _services(path).items():
            if "ports" not in service or deploy.get(name, {}).get("profiles"):
                continue
            assert "ports" in deploy.get(name, {}), f"{name} keeps its 0.0.0.0 port"
    for name, service in deploy.items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port}"


def test_the_workers_health_check_looks_at_the_file_it_touches(
    deploy: dict[str, dict[str, Any]],
) -> None:
    worker = deploy["worker"]
    settings = Settings(
        _env_file=None,
        worker_alive_file=worker["environment"]["INCIDENTPILOT_WORKER_ALIVE_FILE"],
    )
    assert f"find {settings.worker_alive_file} -mmin -1 " in worker["healthcheck"]["test"][1]
    assert settings.lease_ttl_s / 3 * 3 < 60  # three missed beats still fit in the minute


def test_logs_are_deleted_after_a_week() -> None:
    loki = yaml.safe_load((ROOT / "observability/loki/loki.yml").read_text())
    assert loki["limits_config"]["retention_period"] == "168h"
    assert loki["compactor"]["retention_enabled"] is True  # without it nothing is deleted


def test_data_stores_are_not_published(deploy: dict[str, dict[str, Any]]) -> None:
    assert "ports" not in deploy["postgres"]
    assert "ports" not in deploy["redis"]


def test_only_the_app_and_the_backups_reach_the_databases(
    deploy: dict[str, dict[str, Any]],
) -> None:
    networks = yaml.load(DEPLOY.read_text(), Loader=_ComposeLoader)["networks"]  # noqa: S506
    assert networks == {"data": {"internal": True}}, "it must have no way out to the internet"
    on_it = {name for name, service in deploy.items() if "data" in service.get("networks", [])}
    assert on_it == {"postgres", "redis", "backup", "api", "worker"}
    for name in ("postgres", "redis", "backup"):
        assert deploy[name]["networks"] == ["data"], f"{name} needs no other network"
    for path in BASE:
        assert not any("networks" in service for service in _services(path).values())


def test_alert_sink_is_left_out_by_default(deploy: dict[str, dict[str, Any]]) -> None:
    assert deploy["alert-sink"]["profiles"] == ["alert-sink"]


def test_alertmanager_sends_to_the_api_webhook(deploy: dict[str, dict[str, Any]]) -> None:
    env = deploy["alertmanager"]["environment"]
    url = env["ALERT_WEBHOOK_URL"]
    assert _host(url) == "api"
    port = deploy["api"]["command"][deploy["api"]["command"].index("--port") + 1]
    assert url.startswith(f"http://api:{port}/")
    paths = {getattr(route, "path", "") for route in create_app().routes}
    assert url.removeprefix(f"http://api:{port}") in paths
    assert env["ALERT_WEBHOOK_TOKEN"].startswith("${INCIDENTPILOT_WEBHOOK_SECRET:?")


def test_api_listens_where_it_is_published(deploy: dict[str, dict[str, Any]]) -> None:
    command = deploy["api"]["command"]
    assert command[command.index("--host") + 1] == "0.0.0.0"  # noqa: S104 - inside the container
    port = command[command.index("--port") + 1]
    assert deploy["api"]["ports"] == [f"127.0.0.1:{port}:{port}"]
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert f"EXPOSE {port}" in dockerfile
    assert f"127.0.0.1:{port}/healthz" in dockerfile


def test_app_uses_the_deploy_postgres_and_redis(deploy: dict[str, dict[str, Any]]) -> None:
    for name in APP_SERVICES:
        env = deploy[name]["environment"]
        assert _host(env["INCIDENTPILOT_DATABASE_URL"]) == "postgres"
        assert _host(env["INCIDENTPILOT_REDIS_URL"]) == "redis"
        # No password in the URL: secret scanners flag one, and asyncpg reads PGPASSWORD.
        assert ":" not in env["INCIDENTPILOT_DATABASE_URL"].split("//", 1)[1].split("@", 1)[0]
        assert env["PGPASSWORD"] == "${POSTGRES_PASSWORD:?}"
    assert deploy["postgres"]["image"].startswith("pgvector/pgvector:")
    assert "noeviction" in deploy["redis"]["command"]


def test_app_settings_names_are_real(deploy: dict[str, dict[str, Any]]) -> None:
    known = {f"INCIDENTPILOT_{field.upper()}" for field in Settings.model_fields}
    known |= {f"INCIDENTPILOT_OBS_{f.upper()}" for f in ObservabilitySettings.model_fields}
    known |= {f"INCIDENTPILOT_REPO_{f.upper()}" for f in RepoSettings.model_fields}
    for name in APP_SERVICES:
        for key in deploy[name]["environment"]:
            if key.startswith("INCIDENTPILOT_"):
                assert key in known, f"{name}: {key} is not a setting"


def test_app_sends_traces_to_jaeger(deploy: dict[str, dict[str, Any]]) -> None:
    jaeger = _services(ROOT / "observability/docker-compose.yml")["jaeger"]
    assert "4318:4318" in jaeger["ports"]
    for name in APP_SERVICES:
        url = deploy[name]["environment"]["INCIDENTPILOT_OTEL_ENDPOINT"]
        assert url == "http://jaeger:4318"


def test_app_reads_the_checkout_without_docker(deploy: dict[str, dict[str, Any]]) -> None:
    for name in APP_SERVICES:
        service = deploy[name]
        assert service["volumes"] == [".:/repo:ro"]
        assert service["environment"]["INCIDENTPILOT_REPO_ROOT"] == "/repo"
        assert "group_add" not in service
        assert "INCIDENTPILOT_FIX_ENABLED" not in service["environment"]


def test_fixes_overlay_gives_docker_only_to_the_worker(fixes: dict[str, dict[str, Any]]) -> None:
    assert set(fixes) == set(APP_SERVICES)
    for name in APP_SERVICES:
        assert fixes[name]["environment"]["INCIDENTPILOT_FIX_ENABLED"] == "true"
    socket = "/var/run/docker.sock:/var/run/docker.sock"
    assert socket in fixes["worker"]["volumes"]
    assert ".:/repo:ro" in fixes["worker"]["volumes"]
    assert fixes["worker"]["group_add"][0].startswith("${DOCKER_GID:?")
    assert socket not in fixes["api"]["volumes"]
    assert fixes["api"]["volumes"] == [".:/repo"]
    assert fixes["api"]["user"].startswith("${HOST_UID:?")


def test_backups_are_made_with_the_servers_own_tools_and_outlive_the_volumes(
    deploy: dict[str, dict[str, Any]],
) -> None:
    backup = deploy["backup"]
    assert backup["image"] == deploy["postgres"]["image"]  # pg_dump must not be older
    env = backup["environment"]
    assert env["PGHOST"] == "postgres"
    assert env["PGUSER"] == deploy["postgres"]["environment"]["POSTGRES_USER"]
    assert env["PGDATABASE"] == deploy["postgres"]["environment"]["POSTGRES_DB"]
    assert env["PGPASSWORD"] == "${POSTGRES_PASSWORD:?}"
    # A folder and not a volume, and outside the checkout that the app containers can read.
    assert "${BACKUP_DIR:-../incidentpilot-backups}:/backups" in backup["volumes"]
    assert "ports" not in backup


def test_secrets_are_required_and_documented(deploy: dict[str, dict[str, Any]]) -> None:
    text = DEPLOY.read_text()
    example = (ROOT / ".env.example").read_text()
    for secret in REQUIRED_SECRETS:
        assert f"${{{secret}:?" in text, f"{secret} should be required"
        assert re.search(rf"^{secret}=$", example, re.MULTILINE), f"{secret} not in .env.example"
    assert "change-me" not in text
    assert "admin}" not in text


def test_memory_limits_fit_a_4_gb_vm_with_swap(deploy: dict[str, dict[str, Any]]) -> None:
    total = 0
    for path in BASE:
        for name, service in _services(path).items():
            if not deploy.get(name, {}).get("profiles"):
                total += _mib(str(service["mem_limit"]))
    for name, service in deploy.items():
        if "mem_limit" in service:
            total += _mib(str(service["mem_limit"]))
        else:
            assert "image" not in service, f"{name} needs mem_limit"
            assert "build" not in service, f"{name} needs mem_limit"
    budget = VM_MEMORY_MIB + SWAP_MIB - OS_HEADROOM_MIB
    assert total <= budget, f"memory limits add up to {total} MiB"


def test_every_container_log_has_a_size_limit(deploy: dict[str, dict[str, Any]]) -> None:
    public = _services(ROOT / "compose.public.yaml")
    names = {name for path in BASE for name in _services(path)} | set(deploy) | {"proxy"}
    limit = {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}
    for name in names:
        service = public[name] if name == "proxy" else deploy.get(name, {})
        assert service.get("logging") == limit, f"{name} can fill the disk with logs"


def test_image_runs_as_a_user_and_ships_its_data() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert re.search(r"^USER (?!root)\S+", dockerfile, re.MULTILINE)
    assert "uv sync --locked" in dockerfile
    for directory in ("config", "runbooks"):
        assert f"COPY {directory} ./{directory}" in dockerfile
    assert ".env" in (ROOT / ".dockerignore").read_text().split()


def test_the_vm_runs_v2_unless_env_says_otherwise() -> None:
    """ADR-0044: the deploy turns every v2 optimization on, and an empty value in .env is v1."""
    for name in APP_SERVICES:
        value = _services(DEPLOY)[name]["environment"]["INCIDENTPILOT_OPTIMIZATIONS"]
        default = re.fullmatch(r"\$\{INCIDENTPILOT_OPTIMIZATIONS-([a-z_,]+)\}", value)
        assert default is not None, value  # "-", not ":-": a set but empty value keeps v1
        assert {Optimization(name) for name in default.group(1).split(",")} == ALL_OPTIMIZATIONS


def test_a_stopping_worker_has_time_to_hand_its_run_back(
    deploy: dict[str, dict[str, Any]],
) -> None:
    # ADR-0049: the drain must end, and the run go back to the queue, before Docker kills it.
    from incidentpilot.config import Settings

    grace = str(deploy["worker"]["stop_grace_period"])
    assert grace.endswith("s")
    assert int(grace[:-1]) >= Settings(_env_file=None).worker_drain_s + 10


def test_a_stopping_api_has_time_to_put_the_demo_shop_back(
    deploy: dict[str, dict[str, Any]],
) -> None:
    # ADR-0063: open requests may drain first, then the shop is restored twice at 5 s a service.
    grace = str(deploy["api"]["stop_grace_period"])
    assert int(grace.removesuffix("s")) >= DRAIN_S + 20
