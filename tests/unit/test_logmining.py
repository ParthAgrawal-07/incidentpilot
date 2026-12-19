"""Drain-style log template mining (IP-26, ADR-0033)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.domain.logmining import (
    WILDCARD,
    LogLine,
    LogTemplate,
    TemplateMiner,
    mask,
    merge,
    mine,
    similarity,
    tokens,
)

T0 = datetime(2027, 1, 25, 9, 0, tzinfo=UTC)


def lines(*texts: str) -> list[LogLine]:
    return [
        LogLine(id=f"log:{i}", at=T0 + timedelta(seconds=i), text=t) for i, t in enumerate(texts)
    ]


@pytest.mark.parametrize(
    ("raw", "masked"),
    [
        ("timeout after 2000ms", "timeout after <*>"),
        ("order 4812 failed", "order <*> failed"),
        ("request_id=ab12cd34 done", "request_id=<*> done"),
        ("from 10.0.0.12:8080", "from <*>"),
        ("trace 3f9c2a1be04d77aa", "trace <*>"),
        ("id 123e4567-e89b-12d3-a456-426614174000", "id <*>"),
        ("addr 0x7ffde1", "addr <*>"),
        ("cost 12.5% up", "cost <*> up"),
        ("payments-v2 is down", "payments-v2 is down"),  # a name with a digit is not a value
    ],
)
def test_obvious_variables_are_masked(raw: str, masked: str) -> None:
    assert mask(raw) == masked


def test_lines_from_one_print_statement_share_a_template() -> None:
    found = mine(
        lines(
            "ERROR charge 1001 failed: fee_fraction=1.2 must be below 1",
            "ERROR charge 1014 failed: fee_fraction=1.5 must be below 1",
            "WARNING retrying charge 1001 after 200ms backoff",
            "ERROR charge 1027 failed: fee_fraction=1.9 must be below 1",
        )
    )
    assert [(t.count, t.template) for t in found] == [
        (3, "ERROR charge <*> failed: fee_fraction=<*> must be below <*>"),
        (1, "WARNING retrying charge <*> after <*> backoff"),
    ]
    assert found[0].ids == ("log:0", "log:1", "log:3")
    assert (found[0].first_at, found[0].last_at) == (T0, T0 + timedelta(seconds=3))


def test_tokens_that_differ_become_wildcards_when_lines_are_similar_enough() -> None:
    found = mine(lines("login ok for alice", "login ok for bob", "disk is full now"))
    assert [t.template for t in found] == ["login ok for <*>", "disk is full now"]


def test_lines_are_only_compared_within_their_length_and_first_tokens() -> None:
    found = mine(lines("user alice logged in", "user bob logged in"))
    assert len(found) == 2  # Drain routes by the first depth - 2 tokens


def test_dissimilar_lines_of_the_same_length_stay_apart() -> None:
    found = mine(lines("cache miss for key", "pool exhausted for orders"))
    assert len(found) == 2


def test_a_stricter_threshold_keeps_more_templates() -> None:
    texts = ("login ok for alice now", "login ok for bob later")
    assert len(mine(lines(*texts), similarity=0.5)) == 1
    assert len(mine(lines(*texts), similarity=0.9)) == 2


def test_a_full_leaf_folds_new_lines_into_its_best_match() -> None:
    miner = TemplateMiner(similarity=1.0, max_children=1)
    for line in lines("alpha beta gamma", "alpha beta epsilon"):
        miner.add(line)
    (only,) = miner.templates()
    assert only.count == 2
    assert only.template == "alpha beta <*>"


def test_examples_are_the_first_and_last_lines() -> None:
    template = LogTemplate(template="x", count=4, first_at=T0, last_at=T0, ids=("a", "b", "c", "d"))
    assert template.examples() == ("a", "d")
    assert template.examples(3) == ("a", "d", "b")
    assert template.examples(1) == ("a",)
    assert template.examples(0) == ()
    single = LogTemplate(template="x", count=1, first_at=T0, last_at=T0, ids=("a",))
    assert single.examples() == ("a",)


def test_similarity_and_merge() -> None:
    assert similarity(("a", "b"), ("a", "c")) == 0.5
    assert similarity((WILDCARD, "b"), (WILDCARD, "b")) == 0.5  # a wildcard matches nothing
    assert similarity(("a",), ("a", "b")) == 0.0
    assert similarity((), ()) == 1.0
    assert merge(("a", "b"), ("a", "c")) == ("a", WILDCARD)


@pytest.mark.parametrize(("value", "depth"), [(0.0, 4), (1.5, 4), (0.5, 2)])
def test_bad_settings_are_refused(value: float, depth: int) -> None:
    with pytest.raises(ValueError, match="must be"):
        TemplateMiner(similarity=value, depth=depth)


def test_no_lines_mean_no_templates() -> None:
    assert mine([]) == []
    assert tokens("") == ()


@given(st.lists(st.text(alphabet="abc 12=", max_size=20), max_size=30))
def test_every_line_lands_in_exactly_one_template(texts: list[str]) -> None:
    given_lines = lines(*texts)
    found = mine(given_lines)
    covered = [i for t in found for i in t.ids]
    assert sorted(covered) == sorted(line.id for line in given_lines)
    assert sum(t.count for t in found) == len(given_lines)
    assert all(t.first_at <= t.last_at for t in found)
