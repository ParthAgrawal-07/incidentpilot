"""The critic's pure rules: citation checks, verdicts, follow-up planning, the final report."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from incidentpilot.domain.confidence import Certainty
from incidentpilot.domain.findings import CausalRole, Evidence, Finding, RootCauseCategory
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.review import (
    CRITIC_ACTION,
    MAX_FOLLOW_UPS,
    RANKING_INPUT,
    ClaimVerdict,
    Critique,
    RejectedClaim,
    RootCauseReport,
    Verdict,
    apply_verdict,
    build_report,
    check_citations,
    evidence_quality,
    plan_follow_ups,
    recheck_id,
    review_step,
    verdicts_by_claim,
    with_review,
)

T0 = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)
SNAPSHOT = Path(__file__).parent / "snapshots" / "root_cause_report.md"


def ev(cid: str, summary: str = "x", minutes: int = 0, source: str = "loki") -> Evidence:
    return Evidence(
        id=cid,
        source=source,
        query=f"q-{cid}",
        summary=summary,
        observed_at=T0 + timedelta(minutes=minutes),
    )


def finding(
    step_id: str = "logs-payments",
    claim: str = "Payments timed out on the database.",
    *evidence: Evidence,
    confidence: float = 0.8,
    category: RootCauseCategory | None = RootCauseCategory.DATABASE,
    service: str | None = "payments",
) -> Finding:
    return Finding(
        step_id=step_id,
        claim=claim,
        service=service,
        category=category,
        confidence=confidence,
        evidence=evidence or (ev("log:1"),),
    )


def verdict(v: Verdict, claim_id: int = 0, *citations: str, reason: str = "") -> ClaimVerdict:
    return ClaimVerdict(claim_id=claim_id, verdict=v, reason=reason, citations=list(citations))


# ---- the deterministic citation check ---------------------------------------------------------


def test_citations_that_are_all_in_the_store_pass() -> None:
    f = finding("s", "c", ev("log:1"), ev("log:2"))
    assert check_citations(f, {"log:1": ev("log:1"), "log:2": ev("log:2")}) is None


def test_a_fabricated_evidence_id_is_rejected() -> None:
    f = finding("s", "c", ev("log:404"))
    assert check_citations(f, {"log:1": ev("log:1")}) == (
        "cites evidence log:404 that is not in the run's evidence store"
    )


def test_evidence_with_no_citation_id_is_rejected() -> None:
    bare = Evidence(source="loki", query="q", summary="x", observed_at=T0)
    assert check_citations(finding("s", "c", bare), {}) == "cites evidence that has no citation id"


def test_an_edited_excerpt_under_a_real_id_is_rejected() -> None:
    forged = ev("log:1", summary="ERROR: the deploy broke it")
    assert check_citations(finding("s", "c", forged), {"log:1": ev("log:1")}) == (
        "cites evidence log:1 that differs from the stored observation"
    )


# ---- verdicts ----------------------------------------------------------------------------------


def test_supported_keeps_the_finding_and_adds_stored_extra_citations() -> None:
    store = {"log:1": ev("log:1"), "log:2": ev("log:2")}
    kept = apply_verdict(finding(), verdict(Verdict.SUPPORTED, 0, "log:2", "log:9", "log:1"), store)
    assert kept is not None
    assert kept.confidence == 0.8
    assert [e.id for e in kept.evidence] == ["log:1", "log:2"]  # unknown ids are ignored


def test_partial_halves_the_confidence() -> None:
    kept = apply_verdict(finding(confidence=0.7), verdict(Verdict.PARTIAL), {})
    assert kept is not None
    assert kept.confidence == 0.35


@pytest.mark.parametrize("judged", [verdict(Verdict.UNSUPPORTED), None])
def test_unsupported_or_missing_verdicts_drop_the_finding(judged: ClaimVerdict | None) -> None:
    assert apply_verdict(finding(), judged, {}) is None


def test_only_the_first_verdict_per_known_claim_counts() -> None:
    critique = Critique(
        verdicts=[
            verdict(Verdict.SUPPORTED, 0),
            verdict(Verdict.UNSUPPORTED, 0),
            verdict(Verdict.PARTIAL, 1),
            verdict(Verdict.SUPPORTED, 7),
            verdict(Verdict.SUPPORTED, -1),
        ]
    )
    found = verdicts_by_claim(critique, 2)
    assert {k: v.verdict for k, v in found.items()} == {0: Verdict.SUPPORTED, 1: Verdict.PARTIAL}


# ---- adding the critic to a plan ---------------------------------------------------------------


def test_with_review_adds_a_join_step_after_every_other_step() -> None:
    g = TaskGraph.of(Step(id="logs-a", action="logs"), Step(id="code-a", action="code"))
    reviewed = with_review(g)
    critic = reviewed.step("critic")
    assert critic == review_step("critic", {"logs-a", "code-a"})
    assert (critic.action, critic.join, critic.inputs) == (CRITIC_ACTION, True, {"round": 1})


def test_with_review_picks_a_free_id() -> None:
    g = TaskGraph.of(Step(id="critic", action="logs"), Step(id="critic-2", action="logs"))
    assert "critic-3" in with_review(g).ids


# ---- follow-up planning ------------------------------------------------------------------------


CRITIC = review_step("critic", {"logs-payments", "code-payments"})
ORIGINS = {
    "logs-payments": Step(
        id="logs-payments",
        action="logs",
        inputs={"service": "payments", "question": "Why 5xx?"},
        timeout_s=30.0,
        max_attempts=2,
    ),
    "code-payments": Step(id="code-payments", action="code", inputs={"service": "payments"}),
}


def test_each_origin_step_gets_exactly_one_follow_up_and_one_recheck_follows() -> None:
    a = finding("logs-payments", "Claim A")
    b = finding("logs-payments", "Claim B")
    pending, rejected, steps = plan_follow_ups(CRITIC, [(a, "why a"), (b, "why b")], ORIGINS)
    assert rejected == ()
    follow, recheck = steps
    assert follow.id == "critic-f1"
    assert follow.action == "logs"
    assert follow.depends_on == {"critic"}
    assert (follow.timeout_s, follow.max_attempts) == (30.0, 2)
    assert follow.inputs["service"] == "payments"
    assert follow.inputs["follow_up_of"] == "logs-payments"
    assert follow.inputs["question"] == (
        "Find evidence that confirms or contradicts these claims: (1) Claim A (2) Claim B"
    )
    assert recheck.id == recheck_id("critic") == "critic-recheck"
    assert recheck.join
    assert recheck.depends_on == {"critic", "critic-f1"}
    assert recheck.inputs == {"round": 2, "review_of": "critic"}
    assert [(p.finding.claim, p.follow_up) for p in pending] == [
        ("Claim A", "critic-f1"),
        ("Claim B", "critic-f1"),
    ]
    # The new steps join the plan without breaking it.
    TaskGraph.of(*ORIGINS.values(), CRITIC).extended(steps)


def test_claims_from_an_unknown_step_are_rejected_without_a_follow_up() -> None:
    lost = finding("gone-step", "Claim C")
    pending, rejected, steps = plan_follow_ups(CRITIC, [(lost, "no support")], ORIGINS)
    assert (pending, steps) == ((), ())
    assert rejected == (
        RejectedClaim(
            step_id="gone-step",
            claim="Claim C",
            reason="no support; no follow-up investigation was possible",
            service="payments",
        ),
    )


def test_follow_ups_stop_at_the_cap() -> None:
    origins = {f"s{i}": Step(id=f"s{i}", action="logs") for i in range(MAX_FOLLOW_UPS + 2)}
    unsupported = [(finding(sid, f"claim {sid}"), "no") for sid in origins]
    pending, rejected, steps = plan_follow_ups(CRITIC, unsupported, origins)
    assert len(steps) == MAX_FOLLOW_UPS + 1  # the follow-ups plus the recheck
    assert len(pending) == MAX_FOLLOW_UPS
    assert [r.claim for r in rejected] == ["claim s3", "claim s4"]


# ---- the report --------------------------------------------------------------------------------


def sample_report() -> RootCauseReport:
    deploy = finding(
        "code-payments",
        "Commit abc123 removed the database pool timeout an hour before the alert.",
        ev("commit:abc123", "Removed pool timeout setting", minutes=-60, source="git"),
        ev("deploy:42", "payments v2.3.1 deployed", minutes=-45, source="deploys"),
        confidence=0.9,
        category=RootCauseCategory.CODE_CHANGE,
    )
    timeouts = finding(
        "logs-payments",
        "Payments logged database timeouts from 20:00.",
        ev("log:1", "ERROR db timeout", minutes=0),
        confidence=0.7,
    )
    vague = finding("metrics-payments", "Latency rose.", ev("metric:1"), confidence=0.95)
    vague = vague.model_copy(update={"category": None})
    rejected = [
        RejectedClaim(
            step_id="logs-payments",
            claim="The network was down.",
            reason="cites evidence log:404 that is not in the run's evidence store",
        )
    ]
    return build_report([timeouts, vague, deploy], rejected)


def test_the_root_cause_is_the_most_confident_finding_with_a_category() -> None:
    report = sample_report()
    assert report.verified
    assert report.category is RootCauseCategory.CODE_CHANGE
    assert report.service == "payments"
    assert report.model_confidence == 0.9  # the model's own number is kept beside ...
    assert report.confidence < report.model_confidence  # ... a calibrated one (ADR-0043)
    assert report.certainty is Certainty.MEDIUM  # no metric or log signal to check it with
    assert [e.id for e in report.evidence] == ["commit:abc123", "deploy:42"]
    assert [f.step_id for f in report.findings] == [
        "code-payments",
        "logs-payments",
        "metrics-payments",
    ]


def test_the_timeline_is_every_verified_observation_oldest_first() -> None:
    timeline = sample_report().timeline
    assert [t.evidence_id for t in timeline] == ["commit:abc123", "deploy:42", "log:1", "metric:1"]


def test_with_nothing_verified_the_report_names_no_root_cause() -> None:
    gone = RejectedClaim(step_id="s", claim="c", reason="r")
    report = build_report([], [gone])
    assert not report.verified
    assert report.rejected_claims == (gone,)
    assert "No claim survived review" in report.to_markdown()


def test_the_report_round_trips_through_json() -> None:
    report = sample_report()
    assert RootCauseReport.model_validate(report.to_json()) == report


def test_the_markdown_report_matches_its_snapshot() -> None:
    assert sample_report().to_markdown() == SNAPSHOT.read_text(encoding="utf-8")


# ---- evidence precision (IP-19) ---------------------------------------------------------------


def test_evidence_precision_counts_cited_ids_that_exist_and_the_critic_kept() -> None:
    kept = finding("s1", "kept", ev("log:1"), ev("log:2"))
    dropped = finding("s2", "dropped", ev("log:3"))
    store = {"log:1": ev("log:1"), "log:2": ev("log:2"), "log:3": ev("log:3")}
    report = build_report([kept], [])

    quality = evidence_quality([kept, dropped], store, report)

    assert (quality.cited, quality.supported, quality.reviewed) == (3, 2, True)
    assert quality.precision == pytest.approx(2 / 3)


def test_evidence_precision_without_a_review_counts_ids_in_the_store() -> None:
    f = finding("s1", "c", ev("log:1"), ev("ghost:9"))

    quality = evidence_quality([f], {"log:1": ev("log:1")}, None)

    assert (quality.cited, quality.supported, quality.reviewed) == (2, 1, False)
    assert quality.precision == 0.5


def test_evidence_precision_is_none_when_nothing_was_cited() -> None:
    quality = evidence_quality([], {}, None)

    assert quality.precision is None
    assert quality.model_dump()["precision"] is None


def test_evidence_quality_reads_back_its_own_json() -> None:
    quality = evidence_quality([finding("s", "c", ev("log:1"))], {"log:1": ev("log:1")}, None)
    assert type(quality).model_validate_json(quality.model_dump_json()) == quality


def test_symptom_only_report_abstains_and_preserves_evidence() -> None:
    symptom = apply_verdict(
        finding(),
        ClaimVerdict.model_validate({"claim_id": 0, "verdict": "supported", "role": "symptom"}),
        {},
    )
    assert symptom
    report = build_report([symptom], [])
    assert report.root_cause is None
    assert report.timeline
    assert symptom.claim in report.to_markdown()


def test_config_guidance_is_not_a_tested_code_patch() -> None:
    report = build_report([finding(category=RootCauseCategory.CONFIG)], [])
    assert report.configuration_guidance
    assert "No configuration was changed" in report.to_markdown()
    assert not sample_report().configuration_guidance


# ---- the ranking context on the critic's steps (IP-32) ---------------------------------------


def test_the_review_step_and_its_recheck_carry_the_ranking_context() -> None:
    context = RankingContext(
        alert_service="gateway", alert_start=T0, upstreams=frozenset({"payments"})
    )
    origin = Step(id="logs-payments", action="logs", inputs={"service": "payments"})
    graph = with_review(TaskGraph.of(origin), context)
    critic = graph.step("critic")
    assert RankingContext.model_validate(critic.inputs[RANKING_INPUT]) == context
    unsure = finding("logs-payments", "Payments timed out.", ev("log:1"))
    _, _, steps = plan_follow_ups(critic, [(unsure, "vague")], {origin.id: origin})
    recheck = steps[-1]
    assert recheck.inputs[RANKING_INPUT] == critic.inputs[RANKING_INPUT]


def test_without_a_context_the_review_step_has_none() -> None:
    graph = with_review(TaskGraph.of(Step(id="logs-payments", action="logs")))
    assert RANKING_INPUT not in graph.step("critic").inputs


def test_a_claim_without_a_role_is_uncertain_and_never_the_cause() -> None:
    kept = apply_verdict(finding(), verdict(Verdict.SUPPORTED), {})
    assert kept is not None
    assert kept.role is CausalRole.UNCERTAIN
    assert build_report([kept], []).root_cause is None


def test_the_model_is_told_that_every_verdict_needs_a_role() -> None:
    schema = Critique.model_json_schema()["$defs"]["ClaimVerdict"]
    assert "role" in schema["required"]
    assert schema["properties"]["role"]["enum"] == [role.value for role in CausalRole]
