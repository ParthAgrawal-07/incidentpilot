"""Generate one Grafana dashboard per demo service.

Dashboards are code: edit this file, run `make dashboards`, commit the JSON.
A unit test fails if the committed JSON differs from what this script produces.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SERVICES = ("gateway", "orders", "payments", "inventory")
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


def render(service: str) -> str:
    return json.dumps(build_dashboard(service), indent=2, sort_keys=True) + "\n"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for service in SERVICES:
        (OUT_DIR / f"{service}.json").write_text(render(service), encoding="utf-8")


if __name__ == "__main__":
    main()
