"""Generate one Grafana dashboard per demo service, and one for IncidentPilot's own API.

Dashboards are code: edit this file, run `make dashboards`, commit the JSON.
A unit test fails if the committed JSON differs from what this script produces.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SERVICES = ("gateway", "orders", "payments", "inventory")
API_DASHBOARD = "incidentpilot-api"
DASHBOARDS = (*SERVICES, API_DASHBOARD)
OUT_DIR = Path(__file__).parents[1] / "observability" / "grafana" / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}

Panel = dict[str, Any]


def _timeseries(
    panel_id: int, title: str, expr: str, unit: str, grid: tuple[int, int], legend: str = ""
) -> Panel:
    x, y = grid
    return {
        "id": panel_id,
        "type": "timeseries",
        "title": title,
        "datasource": PROM,
        "gridPos": {"h": 8, "w": 12, "x": x, "y": y},
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}},
        "targets": [{"refId": "A", "datasource": PROM, "expr": expr, "legendFormat": legend}],
    }


def build_dashboard(service: str) -> dict[str, Any]:
    sel = f'job="demo", service="{service}"'
    panels: list[Panel] = [
        _timeseries(
            1,
            "Requests per second by status",
            f"sum by (status) (rate(http_requests_total{{{sel}}}[1m]))",
            "reqps",
            (0, 0),
            "{{status}}",
        ),
        _timeseries(
            2,
            "Error rate (5xx share)",
            f'sum(rate(http_requests_total{{{sel}, status=~"5.."}}[1m])) '
            f"/ sum(rate(http_requests_total{{{sel}}}[1m]))",
            "percentunit",
            (12, 0),
            "5xx",
        ),
        _timeseries(
            3,
            "Latency p50 / p95 / p99",
            "histogram_quantile(0.95, sum by (le) "
            f"(rate(http_request_duration_seconds_bucket{{{sel}}}[1m])))",
            "s",
            (0, 8),
            "p95",
        ),
        _timeseries(
            4,
            "Resident memory",
            f"process_resident_memory_bytes{{{sel}}}",
            "bytes",
            (12, 8),
            "rss",
        ),
        _timeseries(
            5,
            "DB query p95 by query",
            "histogram_quantile(0.95, sum by (le, query) "
            f"(rate(db_query_duration_seconds_bucket{{{sel}}}[1m])))",
            "s",
            (0, 16),
            "{{query}}",
        ),
        _timeseries(
            6,
            "Downstream failures by target and reason",
            f"sum by (target, reason) (rate(dependency_errors_total{{{sel}}}[1m]))",
            "reqps",
            (12, 16),
            "{{target}} {{reason}}",
        ),
        {
            "id": 7,
            "type": "logs",
            "title": f"{service} logs",
            "datasource": LOKI,
            "gridPos": {"h": 10, "w": 24, "x": 0, "y": 24},
            "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending"},
            "targets": [
                {"refId": "A", "datasource": LOKI, "expr": f'{{job="demo", service="{service}"}}'}
            ],
        },
    ]
    latency_targets = panels[2]["targets"]
    p95_expr = latency_targets[0]["expr"]
    for ref, quantile, legend in (("B", "0.5", "p50"), ("C", "0.99", "p99")):
        expr = p95_expr.replace("0.95", quantile)
        latency_targets.append(
            {"refId": ref, "datasource": PROM, "expr": expr, "legendFormat": legend}
        )
    return {
        "uid": f"demo-{service}",
        "title": f"Demo / {service}",
        "tags": ["incidentpilot", "demo"],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "10s",
        "time": {"from": "now-15m", "to": "now"},
        "panels": panels,
    }


def build_api_dashboard() -> dict[str, Any]:
    """IncidentPilot's API: p95 by route, error share, traffic, and its log lines (ADR-0053)."""
    sel = 'job="incidentpilot"'
    metric = "incidentpilot_http_request_duration_seconds"

    def quantile(q: str) -> str:
        return f"histogram_quantile({q}, sum by (le) (rate({metric}_bucket{{{sel}}}[5m])))"

    overall = _timeseries(1, "Latency p50 / p95 / p99", quantile("0.95"), "s", (0, 0), "p95")
    for ref, q, legend in (("B", "0.5", "p50"), ("C", "0.99", "p99")):
        overall["targets"].append(
            {"refId": ref, "datasource": PROM, "expr": quantile(q), "legendFormat": legend}
        )
    by_route = _timeseries(
        2,
        "p95 latency by route (alert above 1 s)",
        "incidentpilot:http_request_duration_seconds:p95",
        "s",
        (12, 0),
        "{{method}} {{route}}",
    )
    by_route["fieldConfig"]["defaults"] |= {
        "custom": {"thresholdsStyle": {"mode": "line"}},
        "thresholds": {
            "mode": "absolute",
            "steps": [{"color": "green", "value": None}, {"color": "red", "value": 1}],
        },
    }
    traffic = _timeseries(
        3,
        "Requests per second by status",
        f"sum by (status) (rate({metric}_count{{{sel}}}[5m]))",
        "reqps",
        (0, 8),
        "{{status}}",
    )
    errors = _timeseries(
        4,
        "Error rate (5xx share)",
        f'sum(rate({metric}_count{{{sel}, status=~"5.."}}[5m])) '
        f"/ sum(rate({metric}_count{{{sel}}}[5m]))",
        "percentunit",
        (12, 8),
        "5xx",
    )
    logs = {
        "id": 5,
        "type": "logs",
        "title": "API and worker logs",
        "datasource": LOKI,
        "gridPos": {"h": 10, "w": 24, "x": 0, "y": 16},
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending"},
        "targets": [{"refId": "A", "datasource": LOKI, "expr": f"{{{sel}}}"}],
    }
    return {
        "uid": API_DASHBOARD,
        "title": "IncidentPilot / API",
        "tags": ["incidentpilot"],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "30s",
        "time": {"from": "now-1h", "to": "now"},
        "panels": [overall, by_route, traffic, errors, logs],
    }


def render(name: str) -> str:
    dashboard = build_api_dashboard() if name == API_DASHBOARD else build_dashboard(name)
    return json.dumps(dashboard, indent=2, sort_keys=True) + "\n"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name in DASHBOARDS:
        (OUT_DIR / f"{name}.json").write_text(render(name), encoding="utf-8")


if __name__ == "__main__":
    main()
