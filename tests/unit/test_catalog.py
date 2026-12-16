"""ServiceCatalog: which services exist and what each one calls."""

import pytest
from pydantic import ValidationError

from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo, UnknownServiceError


def catalog() -> ServiceCatalog:
    return ServiceCatalog.of(
        ServiceInfo(name="gateway", depends_on=("orders",)),
        ServiceInfo(name="orders", depends_on=("payments", "inventory"), description="Orders"),
        ServiceInfo(name="payments", code_paths=("demo/services/payments.py",)),
        ServiceInfo(name="inventory"),
    )


def test_lookup_by_name() -> None:
    services = catalog()
    assert services.get("orders").description == "Orders"
    assert "payments" in services
    assert "billing" not in services
    assert services.names == ("gateway", "inventory", "orders", "payments")


def test_unknown_service_is_a_key_error_naming_the_service() -> None:
    with pytest.raises(UnknownServiceError, match="'billing'") as info:
        catalog().get("billing")
    assert isinstance(info.value, KeyError)
    assert info.value.service == "billing"


def test_dependencies_are_direct_and_sorted() -> None:
    services = catalog()
    assert services.dependencies("orders") == ("inventory", "payments")
    assert services.dependencies("gateway") == ("orders",)
    assert services.dependencies("payments") == ()


def test_dependencies_of_an_unknown_service_are_empty() -> None:
    """An alert can name a service nobody catalogued; it simply has no known dependencies."""
    assert catalog().dependencies("billing") == ()


def test_service_defaults() -> None:
    info = ServiceInfo(name="payments")
    assert info.description == ""
    assert info.depends_on == ()
    assert info.code_paths == ()


@pytest.mark.parametrize("bad", ["", "Payments", "has space", "1st"])
def test_service_names_are_slugs(bad: str) -> None:
    with pytest.raises(ValidationError):
        ServiceInfo(name=bad)


def test_duplicate_names_are_refused() -> None:
    with pytest.raises(ValueError, match="'payments' is listed more than once"):
        ServiceCatalog.of(ServiceInfo(name="payments"), ServiceInfo(name="payments"))


def test_dependencies_must_be_catalogued() -> None:
    with pytest.raises(ValueError, match="'orders' depends on unknown service 'billing'"):
        ServiceCatalog.of(ServiceInfo(name="orders", depends_on=("billing",)))


def test_a_service_cannot_depend_on_itself() -> None:
    with pytest.raises(ValueError, match="'orders' depends on itself"):
        ServiceCatalog.of(ServiceInfo(name="orders", depends_on=("orders",)))


def test_an_empty_catalog_is_allowed() -> None:
    assert ServiceCatalog.of().names == ()
