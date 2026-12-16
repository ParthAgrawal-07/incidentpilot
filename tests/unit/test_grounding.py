"""Grounding: a claim becomes a Finding only if it cites evidence a tool returned."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from incidentpilot.domain.findings import Evidence, RootCauseCategory
from incidentpilot.domain.grounding import AgentReport, ClaimDraft, ground_claims

AT = datetime(2026, 12, 15, 20, 1, tzinfo=UTC)
LOG = Evidence(
    id="log:aa", source="loki", query='{service="orders"}', summary="500", observed_at=AT
)
METRIC = Evidence(
    id="metric:bb", source="prometheus", query="rate(x)", summary="12%", observed_at=AT
)
EVIDENCE = {"log:aa": LOG, "metric:bb": METRIC}


def report(*claims: ClaimDraft) -> AgentReport:
    return AgentReport(summary="s", claims=list(claims))


def test_a_cited_claim_becomes_a_finding_with_its_evidence() -> None:
    grounded = ground_claims(
        "logs-orders",
        report(
            ClaimDraft(
                claim=" orders returns 500 on POST /orders ",
                citations=["metric:bb", "log:aa", "metric:bb"],
                confidence=0.8,
                category="Application",
                service="Payments ",
            )
        ),
        EVIDENCE,
        default_service="orders",
    )
    assert grounded.dropped == ()
    (finding,) = grounded.findings
    assert finding.step_id == "logs-orders"
    assert finding.claim == "orders returns 500 on POST /orders"
    assert finding.evidence == (METRIC, LOG)
    assert finding.confidence == 0.8
    assert finding.category is RootCauseCategory.APPLICATION
    assert finding.service == "payments"


def test_defaults_service_from_the_step_and_ignores_unknown_categories() -> None:
    grounded = ground_claims(
        "m",
        report(ClaimDraft(claim="x", citations=["log:aa"], category="cosmic rays")),
        EVIDENCE,
        default_service="orders",
    )
    (finding,) = grounded.findings
    assert finding.service == "orders"
    assert finding.category is None
    assert finding.confidence == 0.5


def test_a_blank_service_falls_back_to_the_step_service() -> None:
    grounded = ground_claims(
        "m", report(ClaimDraft(claim="x", citations=["log:aa"], service="  ")), EVIDENCE, "orders"
    )
    assert grounded.findings[0].service == "orders"


def test_a_claim_citing_evidence_no_tool_returned_is_dropped() -> None:
    grounded = ground_claims(
        "m",
        report(
            ClaimDraft(claim="real", citations=["log:aa"]),
            ClaimDraft(claim="made up", citations=["log:aa", "log:zz", "commit:12"]),
        ),
        EVIDENCE,
        "orders",
    )
    assert [f.claim for f in grounded.findings] == ["real"]
    (dropped,) = grounded.dropped
    assert dropped.claim == "made up"
    assert dropped.unknown_citations == ("log:zz", "commit:12")
    assert dropped.reason == "cites evidence no tool returned: log:zz, commit:12"


def test_a_claim_with_no_citations_or_no_text_is_dropped() -> None:
    grounded = ground_claims(
        "m",
        report(
            ClaimDraft(claim="uncited", citations=[]), ClaimDraft(claim="  ", citations=["log:aa"])
        ),
        EVIDENCE,
        "orders",
    )
    assert grounded.findings == ()
    assert [(d.claim, d.reason, d.unknown_citations) for d in grounded.dropped] == [
        ("uncited", "cites no evidence", ()),
        ("", "the claim is empty", ()),
    ]


def test_no_claims_no_findings() -> None:
    grounded = ground_claims("m", AgentReport(), EVIDENCE, None)
    assert grounded.findings == ()
    assert grounded.dropped == ()


def test_report_defaults_and_confidence_bounds() -> None:
    assert AgentReport().summary == ""
    assert AgentReport().claims == []
    draft = ClaimDraft(claim="x")
    assert draft.citations == []
    assert draft.category is None
    assert draft.service is None
    with pytest.raises(ValidationError):
        ClaimDraft(claim="x", confidence=1.5)
    with pytest.raises(ValidationError):
        ClaimDraft(claim="x", confidence=-0.1)
