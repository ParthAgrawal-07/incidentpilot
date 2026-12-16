"""Loading the service catalog from YAML, including the demo shop's catalog."""

import re
from pathlib import Path

import pytest

from incidentpilot.adapters.catalog import CatalogFileError, load_service_catalog

ROOT = Path(__file__).parents[2]


def test_loads_services_with_their_calls_and_code(tmp_path: Path) -> None:
    path = tmp_path / "services.yaml"
    path.write_text(
        "services:\n"
        "  orders:\n"
        "    description: Takes orders\n"
        "    depends_on: [payments]\n"
        "    code_paths: [src/orders.py]\n"
        "  payments: {}\n"
        "  ledger:\n"
    )
    catalog = load_service_catalog(path)
    assert catalog.names == ("ledger", "orders", "payments")
    orders = catalog.get("orders")
    assert orders.description == "Takes orders"
    assert orders.depends_on == ("payments",)
    assert orders.code_paths == ("src/orders.py",)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "must hold a 'services' mapping"),
        ("services: [a, b]", "must hold a 'services' mapping"),
        ("services:\n  orders: [x]\n", "service 'orders' must be a mapping"),
        ("services:\n  orders:\n    depends_on: [billing]\n", "unknown service 'billing'"),
        ("services:\n  Orders: {}\n", "invalid service catalog"),
        ("services: {a: {colour: red}}", "invalid service catalog"),
        ("services: [", "is not valid YAML"),
    ],
)
def test_bad_files_say_what_is_wrong(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "services.yaml"
    path.write_text(text)
    with pytest.raises(CatalogFileError, match=re.escape(message)) as info:
        load_service_catalog(path)
    assert str(path) in str(info.value)


def test_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(CatalogFileError, match="cannot read"):
        load_service_catalog(tmp_path / "nope.yaml")


def test_the_demo_catalog_matches_the_demo_services() -> None:
    catalog = load_service_catalog(ROOT / "config/services.yaml")
    demo = {p.stem for p in (ROOT / "demo/services").glob("*.py")} - {"__init__", "alert_sink"}
    assert set(catalog.names) == demo
    assert catalog.dependencies("gateway") == ("orders",)
    assert catalog.dependencies("orders") == ("inventory", "payments")
    for name in catalog.names:
        for path in catalog.get(name).code_paths:
            assert (ROOT / path).is_file(), path
