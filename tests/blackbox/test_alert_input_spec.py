"""Black-box: which alerts are accepted (FR-1), by equivalence classes and boundary values.

Partitions come from the Alert contract: a non-empty name and service, one of three
severities, optional summary and labels, and no unknown fields.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from incidentpilot.domain.models import Alert, Severity
from tests.conftest import FROZEN_NOW

VALID: dict[str, Any] = {
    "name": "HighErrorRate",
    "service": "payments",
    "severity": "critical",
    "starts_at": FROZEN_NOW.isoformat(),
}


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({}, id="all-valid"),
        pytest.param({"name": "A"}, id="name-boundary-1-char"),
        pytest.param({"service": "s"}, id="service-boundary-1-char"),
        pytest.param({"severity": "info"}, id="severity-info"),
        pytest.param({"severity": "warning"}, id="severity-warning"),
        pytest.param({"summary": ""}, id="summary-empty-allowed"),
        pytest.param({"labels": {"team": "demo"}}, id="labels-present"),
    ],
)
def test_valid_partitions_are_accepted(change: dict[str, Any]) -> None:
    alert = Alert.model_validate({**VALID, **change})
    assert alert.severity in set(Severity)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"name": ""}, id="name-boundary-0-chars"),
        pytest.param({"service": ""}, id="service-boundary-0-chars"),
        pytest.param({"severity": "page"}, id="severity-unknown"),
        pytest.param({"severity": "CRITICAL"}, id="severity-wrong-case"),
        pytest.param({"starts_at": "yesterday"}, id="timestamp-not-iso"),
        pytest.param({"runbook": "x"}, id="unknown-field"),
        pytest.param({"labels": {"team": 1}}, id="label-value-not-string"),
    ],
)
def test_invalid_partitions_are_rejected(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Alert.model_validate({**VALID, **change})


@pytest.mark.parametrize("missing", ["name", "service", "severity", "starts_at"])
def test_every_required_field_is_required(missing: str) -> None:
    data = {k: v for k, v in VALID.items() if k != missing}
    with pytest.raises(ValidationError):
        Alert.model_validate(data)


def test_alert_is_immutable() -> None:
    alert = Alert.model_validate(VALID)
    with pytest.raises(ValidationError):
        alert.name = "Other"  # type: ignore[misc]
