"""Black-box: the demo services' HTTP contract, tested only through HTTP.

Techniques: boundary-value analysis on documented limits (qty 1..100, fault duration
0 < d <= 3600) and a decision table for the gateway's checkout outcome.
"""

import pytest

from tests.support.demo_fixtures import Demo


@pytest.mark.parametrize(
    ("qty", "status"),
    [
        ("-1", 422),
        ("0", 422),  # just below the lower bound
        ("1", 200),  # lower bound
        ("2", 200),
        ("99", 200),
        ("100", 200),  # upper bound
        ("101", 422),  # just above the upper bound
        ("1.5", 422),  # not an integer
        ("ten", 422),
    ],
)
def test_checkout_quantity_boundaries(demo: Demo, qty: str, status: int) -> None:
    # Widget stock covers every in-range quantity, so only the boundary decides the result.
    response = demo.clients["gateway"].get("/checkout", params={"item": "widget", "qty": qty})
    assert response.status_code == status


@pytest.mark.parametrize(("item", "status"), [("", 422), ("w", 200), ("widget", 200)])
def test_checkout_item_name_boundaries(demo: Demo, item: str, status: int) -> None:
    assert demo.clients["gateway"].get("/checkout", params={"item": item}).status_code == status


@pytest.mark.parametrize(
    ("duration_s", "status"),
    [(0, 422), (0.001, 200), (3600, 200), (3600.001, 422), (-5, 422)],
)
def test_fault_duration_boundaries(demo: Demo, duration_s: float, status: int) -> None:
    response = demo.clients["payments"].post(
        "/inject-fault", json={"type": "latency", "params": {"ms": 1}, "duration_s": duration_s}
    )
    assert response.status_code == status


def test_unknown_fault_type_is_rejected(demo: Demo) -> None:
    response = demo.clients["payments"].post("/inject-fault", json={"type": "meteor"})
    assert response.status_code == 422


# Decision table: (payments fault, inventory fault) -> what the shopper sees at the gateway.
@pytest.mark.parametrize(
    ("payments_fault", "inventory_fault", "expected"),
    [
        (None, None, 200),
        ({"type": "error_rate", "params": {"rate": 1.0}}, None, 502),
        (None, {"type": "error_rate", "params": {"rate": 1.0}}, 502),
        ({"type": "dependency_timeout", "params": {"target": "*"}}, None, 200),
        (None, {"type": "latency", "params": {"ms": 1}}, 200),
    ],
)
def test_checkout_outcome_decision_table(
    demo: Demo,
    payments_fault: dict[str, object] | None,
    inventory_fault: dict[str, object] | None,
    expected: int,
) -> None:
    for service, fault in (("payments", payments_fault), ("inventory", inventory_fault)):
        if fault is not None:
            assert demo.clients[service].post("/inject-fault", json=fault).status_code == 200
    assert demo.clients["gateway"].get("/checkout").status_code == expected


@pytest.mark.parametrize(
    ("fault", "params"),
    [
        ("error_rate", {"rate": "not a probability"}),
        ("error_rate", {"rate": 1.01}),
        ("log_noise", {"rate": -0.1}),
        ("latency", {"ms": "NaN"}),
        ("slow_query", {"ms": "inf"}),
        ("latency", {"seconds": 0.1}),
        ("memory_leak", {"mb_per_request": 257}),
        ("dependency_timeout", {"target": " "}),
    ],
)
def test_invalid_fault_controls_leave_the_shop_healthy(
    demo: Demo, fault: str, params: dict[str, object]
) -> None:
    response = demo.clients["payments"].post(
        "/inject-fault", json={"type": fault, "params": params}
    )
    assert response.status_code == 422
    assert demo.clients["gateway"].get("/checkout").status_code == 200
