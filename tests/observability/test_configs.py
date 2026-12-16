"""Cheap structural checks; CI's observability job runs promtool, amtool and the real stack."""

from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
OBS = ROOT / "observability"
REQUIRED_ALERTS = {"ServiceDown", "HighErrorRate", "HighLatency", "MemoryGrowth"}


def _yaml(path: Path) -> dict[str, object]:
    data = yaml.safe_load(path.read_text())
    assert isinstance(data, dict)
    return data


def test_required_alerts_exist_with_severity_and_summary() -> None:
    groups = _yaml(OBS / "prometheus/rules/demo-alerts.yml")["groups"]
    assert isinstance(groups, list)
    rules = {rule["alert"]: rule for group in groups for rule in group["rules"]}
    assert rules.keys() >= REQUIRED_ALERTS
    for rule in rules.values():
        assert rule["labels"]["severity"] in {"warning", "critical"}
        assert rule["annotations"]["summary"]


def test_prometheus_scrapes_every_demo_service() -> None:
    config = _yaml(OBS / "prometheus/prometheus.yml")
    jobs = config["scrape_configs"]
    assert isinstance(jobs, list)
    demo = next(job for job in jobs if job["job_name"] == "demo")
    services = {target["labels"]["service"] for target in demo["static_configs"]}
    assert services == {"gateway", "orders", "payments", "inventory"}


def test_alertmanager_webhook_url_is_configurable() -> None:
    template = (OBS / "alertmanager/alertmanager.yml.tmpl").read_text()
    assert "__ALERT_WEBHOOK_URL__" in template
    rendered = yaml.safe_load(
        template.replace("__ALERT_WEBHOOK_URL__", "http://x/alerts").replace(
            "__ALERT_WEBHOOK_TOKEN__", "t0ken"
        )
    )
    receiver = rendered["receivers"][0]["webhook_configs"][0]
    assert receiver["url"] == "http://x/alerts"
    assert receiver["send_resolved"] is True
    assert receiver["http_config"]["authorization"] == {"type": "Bearer", "credentials": "t0ken"}


def test_compose_renders_both_alertmanager_placeholders() -> None:
    services = _yaml(OBS / "docker-compose.yml")["services"]
    assert isinstance(services, dict)
    service = services["alertmanager"]
    command = " ".join(service["command"])
    assert "__ALERT_WEBHOOK_URL__" in command
    assert "__ALERT_WEBHOOK_TOKEN__" in command
    assert "ALERT_WEBHOOK_TOKEN" in service["environment"]


def test_memory_limits_fit_in_6_gb() -> None:
    total = 0
    for compose in (ROOT / "demo/docker-compose.yml", OBS / "docker-compose.yml"):
        services = _yaml(compose)["services"]
        assert isinstance(services, dict)
        for name, service in services.items():
            limit = str(service.get("mem_limit", ""))
            assert limit.endswith("m"), f"{compose.name}:{name} needs mem_limit in MiB"
            total += int(limit.removesuffix("m"))
    assert total <= 6 * 1024, f"memory limits add up to {total} MiB"
