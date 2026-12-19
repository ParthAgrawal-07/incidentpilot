"""Invariants of the causal ranking (IP-32): more support never hurts, order is stable."""

from __future__ import annotations

import itertools
from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.domain.findings import CausalRole, Evidence, Finding, RootCauseCategory
from incidentpilot.domain.ranking import is_clear_cause, rank, score
from tests.unit.test_ranking import CONTEXT, T0

pytestmark = pytest.mark.property

SERVICES = ("gateway", "orders", "inventory", "payments")
SOURCES = ("loki", "prometheus", "git", "code", "runbooks")


@st.composite
def evidence(draw: st.DrawFn) -> Evidence:
    return Evidence(
        id=f"e:{draw(st.integers(0, 10_000))}",
        source=draw(st.sampled_from(SOURCES)),
        query="q",
        summary="s",
        observed_at=T0 + timedelta(minutes=draw(st.integers(-120, 120))),
    )


@st.composite
def findings(draw: st.DrawFn) -> Finding:
    return Finding(
        step_id="s",
        claim=f"claim {draw(st.integers(0, 10_000))}",
        service=draw(st.sampled_from(SERVICES)),
        category=draw(st.none() | st.sampled_from(RootCauseCategory)),
        confidence=draw(st.floats(0, 1)),
        evidence=tuple(draw(st.lists(evidence(), min_size=1, max_size=5))),
        role=draw(st.none() | st.sampled_from(CausalRole)),
        contradicted_by=tuple(draw(st.lists(st.just("e:x"), max_size=1))),
    )


@given(findings(), evidence())
def test_more_evidence_never_lowers_a_score(f: Finding, extra: Evidence) -> None:
    more = f.model_copy(update={"evidence": (*f.evidence, extra)})
    assert score(more, CONTEXT).score >= score(f, CONTEXT).score


@given(findings())
def test_a_contradiction_never_raises_a_score(f: Finding) -> None:
    contradicted = f.model_copy(update={"contradicted_by": ("e:against",)})
    assert score(contradicted, CONTEXT).score <= score(f, CONTEXT).score


@given(findings())
def test_naming_the_cause_never_ranks_below_any_other_role(f: Finding) -> None:
    as_cause = score(f.model_copy(update={"role": CausalRole.CAUSE}), CONTEXT).score
    assert as_cause >= score(f, CONTEXT).score


@given(st.lists(findings(), max_size=8))
def test_the_ranking_is_a_best_first_permutation_that_keeps_ties_in_order(
    items: list[Finding],
) -> None:
    ranked, scores = rank(items, CONTEXT)
    assert sorted(map(id, ranked)) == sorted(map(id, items))
    values = [(is_clear_cause(f), s.score) for f, s in zip(ranked, scores, strict=True)]
    assert values == sorted(values, reverse=True)
    position = {id(item): i for i, item in enumerate(items)}  # equal findings may repeat
    for a, b in itertools.pairwise(ranked):
        same = score(a, CONTEXT).score == score(b, CONTEXT).score
        if same and is_clear_cause(a) == is_clear_cause(b):
            assert position[id(a)] < position[id(b)]
