"""System tests: real containers, real HTTP, real Prometheus and Loki.

Each test checks a requirement end to end across process boundaries, which unit and
integration tests cannot: a checkout crosses four containers, telemetry reaches the
observability stack, and an injected fault is visible and recoverable.
"""

import uuid

import httpx

from tests.support.stack import StackUrls, wait_until


def _prom_value(http: httpx.Client, stack: StackUrls, query: str) -> float:
    body = http.get(f"{stack.prometheus}/api/v1/query", params={"query": query}).json()
    result = body["data"]["result"]
    return float(result[0]["value"][1]) if result else 0.0


def test_checkout_crosses_all_four_services(stack: StackUrls, http: httpx.Client) -> None:
    response = http.get(f"{stack.gateway}/checkout", params={"item": "widget", "qty": 3})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "confirmed"
    order = body["order"]
    assert order["qty"] == 3
    assert order["order_id"]
    assert order["amount"] > 0


def test_trace_id_is_propagated_and_echoed(stack: StackUrls, http: httpx.Client) -> None:
    trace_id = uuid.uuid4().hex
    response = http.get(f"{stack.gateway}/checkout", headers={"X-Trace-Id": trace_id})
    assert response.headers["X-Trace-Id"] == trace_id


def test_prometheus_scrapes_every_demo_service(stack: StackUrls, http: httpx.Client) -> None:
    wait_until(
        lambda: _prom_value(http, stack, 'sum(up{job="demo"})') == 4,
        timeout_s=90,
        what="Prometheus to report 4 demo targets up",
    )


def test_traffic_shows_up_in_prometheus(stack: StackUrls, http: httpx.Client) -> None:
    query = 'sum(http_requests_total{job="demo", service="gateway", route="/checkout"})'
    before = _prom_value(http, stack, query)
    for _ in range(5):
        http.get(f"{stack.gateway}/checkout")
    wait_until(
        lambda: _prom_value(http, stack, query) >= before + 5,
        timeout_s=60,
        what="5 more gateway checkouts in Prometheus",
    )


def test_logs_with_our_trace_id_reach_loki(stack: StackUrls, http: httpx.Client) -> None:
    trace_id = uuid.uuid4().hex
    http.get(f"{stack.gateway}/checkout", headers={"X-Trace-Id": trace_id})

    def found_in_every_service() -> bool:
        body = http.get(
            f"{stack.loki}/loki/api/v1/query_range",
            params={"query": f'{{job="demo"}} |= "{trace_id}"', "limit": 50, "since": "5m"},
        ).json()
        services = {stream["stream"].get("service") for stream in body["data"]["result"]}
        return {"gateway", "orders", "payments", "inventory"} <= services

    wait_until(found_in_every_service, timeout_s=90, what="logs for one trace from all 4 services")


def test_injected_fault_degrades_then_recovers(stack: StackUrls, http: httpx.Client) -> None:
    fault = {"type": "error_rate", "params": {"rate": 1.0}, "duration_s": 60}
    assert http.post(f"{stack.payments}/inject-fault", json=fault).status_code == 200
    assert http.get(f"{stack.gateway}/checkout").status_code == 502
    assert http.post(f"{stack.payments}/clear-faults").status_code == 200
    assert http.get(f"{stack.gateway}/checkout").status_code == 200


def test_alertmanager_routes_to_the_alert_sink(stack: StackUrls, http: httpx.Client) -> None:
    assert http.get(f"{stack.alertmanager}/-/healthy").status_code == 200
    status = http.get(f"{stack.alertmanager}/api/v2/status").json()
    config = status["config"]["original"]
    assert "receiver: incidentpilot" in config
    assert "webhook_configs" in config
    assert http.get(f"{stack.alert_sink}/health").json()["status"] == "ok"


def test_alert_sink_accepts_and_keeps_a_webhook(stack: StackUrls, http: httpx.Client) -> None:
    payload = {
        "receiver": "incidentpilot",
        "status": "firing",
        "alerts": [{"labels": {"alertname": "SystemTest"}}],
    }
    response = http.post(f"{stack.alert_sink}/alerts", json=payload)
    assert response.status_code == 202, response.text
    kept = http.get(f"{stack.alert_sink}/alerts").json()
    assert any(entry["payload"] == payload for entry in kept)
