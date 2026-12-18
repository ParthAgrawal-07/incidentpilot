import logging

import pytest

from demo.common.faults import FaultType
from demo.services.payments import InvalidConfigError, fee_for
from tests.support.demo_fixtures import Demo


def _inject(demo: Demo, service: str, fault: FaultType, **params: float | str) -> None:
    response = demo.clients[service].post(
        "/inject-fault", json={"type": fault, "params": params, "duration_s": 60}
    )
    assert response.status_code == 200


def test_checkout_flows_through_all_services(demo: Demo) -> None:
    response = demo.clients["gateway"].get("/checkout", params={"item": "widget", "qty": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "confirmed"
    assert body["order"]["amount"] == 20.0


def test_out_of_stock_is_rejected_not_an_error(demo: Demo) -> None:
    response = demo.clients["gateway"].get("/checkout", params={"item": "gizmo", "qty": 41})
    assert response.status_code == 200
    assert response.json()["order"] == {"status": "rejected", "reason": "out of stock"}


def test_gateway_validates_quantity(demo: Demo) -> None:
    assert demo.clients["gateway"].get("/checkout", params={"qty": 0}).status_code == 422


@pytest.mark.parametrize("service", ["gateway", "orders", "payments", "inventory"])
def test_every_service_has_health_and_metrics(demo: Demo, service: str) -> None:
    client = demo.clients[service]
    assert client.get("/health").json() == {"status": "ok", "service": service}
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "process_resident_memory_bytes" in metrics.text or "python_gc" in metrics.text


def test_trace_id_is_propagated_downstream(demo: Demo) -> None:
    response = demo.clients["gateway"].get("/checkout", headers={"X-Trace-Id": "abc123"})
    assert response.headers["X-Trace-Id"] == "abc123"


def test_error_rate_fault_returns_500_and_counts_errors(demo: Demo) -> None:
    _inject(demo, "payments", FaultType.ERROR_RATE, rate=1.0)
    response = demo.clients["gateway"].get("/checkout")
    assert response.status_code == 502  # orders reports its dependency failed
    metrics = demo.clients["payments"].get("/metrics").text
    assert 'http_errors_total{method="POST",route="/charge",service="payments",status="500"}' in (
        metrics
    )


def test_clear_faults_restores_service(demo: Demo) -> None:
    _inject(demo, "payments", FaultType.ERROR_RATE, rate=1.0)
    demo.clients["payments"].post("/clear-faults")
    assert demo.clients["gateway"].get("/checkout").status_code == 200


def test_bad_config_breaks_payments(demo: Demo) -> None:
    _inject(demo, "payments", FaultType.BAD_CONFIG, key="fee_percent", value="-5")
    assert demo.clients["payments"].post("/charge", json={"amount": 10}).status_code == 500


def test_dependency_timeout_gives_504(demo: Demo) -> None:
    _inject(demo, "orders", FaultType.DEPENDENCY_TIMEOUT, target="inventory")
    assert demo.clients["orders"].post(
        "/orders", json={"item": "widget", "qty": 1}
    ).status_code == (504)
    metrics = demo.clients["orders"].get("/metrics").text
    assert 'dependency_errors_total{reason="timeout",service="orders",target="inventory"}' in (
        metrics
    )


def test_latency_fault_slows_requests(demo: Demo) -> None:
    _inject(demo, "inventory", FaultType.LATENCY, ms=150)
    response = demo.clients["inventory"].get("/stock/widget")
    assert response.status_code == 200
    metrics = demo.clients["inventory"].get("/metrics").text
    assert 'http_request_duration_seconds_bucket{le="0.1",method="GET",route="/stock/widget"' in (
        metrics
    )


def test_slow_query_shows_in_db_histogram(demo: Demo) -> None:
    _inject(demo, "inventory", FaultType.SLOW_QUERY, ms=120)
    demo.clients["inventory"].get("/stock/widget")
    metrics = demo.clients["inventory"].get("/metrics").text
    assert 'db_query_duration_seconds_count{query="select_stock",service="inventory"} 1.0' in (
        metrics
    )


def test_memory_leak_fault_holds_memory(demo: Demo) -> None:
    _inject(demo, "orders", FaultType.MEMORY_LEAK, mb_per_request=1)
    demo.clients["orders"].post("/orders", json={"item": "widget", "qty": 1})
    assert demo.contexts["orders"].faults.leak_memory() >= 2 * 1024 * 1024


def test_inject_fault_rejects_unknown_type(demo: Demo) -> None:
    response = demo.clients["orders"].post("/inject-fault", json={"type": "meteor"})
    assert response.status_code == 422


@pytest.mark.parametrize(("amount", "percent", "fee"), [(100, "2.5", 2.5), (10, "0", 0.0)])
def test_fee_for(amount: float, percent: str, fee: float) -> None:
    assert fee_for(amount, percent) == fee


@pytest.mark.parametrize("percent", ["-5", "11"])
def test_fee_for_rejects_out_of_range(percent: str) -> None:
    with pytest.raises(InvalidConfigError):
        fee_for(10, percent)


class Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _listen(demo: Demo, service: str) -> Lines:
    lines = Lines()
    demo.contexts[service].log.addHandler(lines)
    return lines


def test_quiet_logs_silence_the_service_but_not_its_errors(demo: Demo) -> None:
    lines = _listen(demo, "payments")
    _inject(demo, "payments", FaultType.QUIET_LOGS)
    _inject(demo, "payments", FaultType.ERROR_RATE, rate=1.0)
    assert demo.clients["gateway"].get("/checkout").status_code == 502
    assert lines.records == []
    assert "http_errors_total" in demo.clients["payments"].get("/metrics").text


def test_quiet_metrics_answer_the_scrape_with_no_samples(demo: Demo) -> None:
    _inject(demo, "inventory", FaultType.QUIET_METRICS)
    metrics = demo.clients["inventory"].get("/metrics")
    assert metrics.status_code == 200  # Prometheus still sees up == 1
    assert metrics.text == ""
    assert demo.clients["gateway"].get("/checkout").status_code == 200


def test_log_noise_logs_a_misleading_error_while_the_service_works(demo: Demo) -> None:
    lines = _listen(demo, "orders")
    _inject(demo, "orders", FaultType.LOG_NOISE, message="inventory cache stale", rate=1.0)
    assert demo.clients["gateway"].get("/checkout").status_code == 200
    errors = [r.getMessage() for r in lines.records if r.levelno == logging.ERROR]
    assert errors == ["inventory cache stale"]
    assert "http_errors_total{" not in demo.clients["orders"].get("/metrics").text
