from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from benchmark.catalog import Category
from incidentpilot.domain.findings import Evidence, Finding, RootCauseCategory

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def evidence() -> Evidence:
    return Evidence(
        source="prometheus",
        query='rate(http_requests_total{service="payments",status="500"}[5m])',
        summary="payments 5xx rate went from 0 to 4 per second at 10:02",
        observed_at=NOW,
    )


def test_finding_keeps_its_evidence() -> None:
    finding = Finding(
        step_id="metrics",
        claim="payments is failing requests",
        service="payments",
        category=RootCauseCategory.APPLICATION,
        confidence=0.8,
        evidence=(evidence(),),
    )
    assert finding.evidence[0].source == "prometheus"


def test_a_finding_without_evidence_cannot_be_built() -> None:
    with pytest.raises(ValidationError):
        Finding(step_id="metrics", claim="it is payments", confidence=0.9, evidence=())


@pytest.mark.parametrize("confidence", [-0.01, 1.01])
def test_confidence_is_between_zero_and_one(confidence: float) -> None:
    with pytest.raises(ValidationError):
        Finding(step_id="m", claim="c", confidence=confidence, evidence=(evidence(),))


@pytest.mark.parametrize("field", ["source", "query", "summary"])
def test_evidence_fields_cannot_be_empty(field: str) -> None:
    data = evidence().model_dump()
    data[field] = ""
    with pytest.raises(ValidationError):
        Evidence.model_validate(data)


def test_categories_match_the_benchmark_ground_truth() -> None:
    assert {c.value for c in RootCauseCategory} == {c.value for c in Category}
