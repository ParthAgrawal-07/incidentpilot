"""Property-based tests for what every tool server shares: citation ids, clipping, ranges."""

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.mcp_servers.common import (
    CITATION_HASH_CHARS,
    TimeRangeError,
    check_range,
    citation_id,
    clip,
)

pytestmark = pytest.mark.property

json_scalars = st.none() | st.booleans() | st.integers() | st.text(max_size=20)
labels = st.dictionaries(st.text(max_size=8), st.text(max_size=8), max_size=5)
kinds = st.sampled_from(["metric", "log", "alert", "commit", "code", "runbook"])


@given(kind=kinds, parts=st.lists(json_scalars | labels, max_size=5))
def test_same_parts_same_id(kind: str, parts: list[object]) -> None:
    first = citation_id(kind, *parts)
    assert first == citation_id(kind, *parts)
    prefix, digest = first.split(":")
    assert prefix == kind
    assert len(digest) == CITATION_HASH_CHARS
    assert all(c in "0123456789abcdef" for c in digest)


@given(kind=kinds, mapping=labels)
def test_key_order_never_changes_an_id(kind: str, mapping: dict[str, str]) -> None:
    reversed_mapping = dict(reversed(list(mapping.items())))
    assert citation_id(kind, mapping) == citation_id(kind, reversed_mapping)


@given(kind=kinds, a=st.text(max_size=30), b=st.text(max_size=30))
def test_different_parts_different_ids(kind: str, a: str, b: str) -> None:
    if a != b:
        assert citation_id(kind, a) != citation_id(kind, b)


@given(text=st.text(max_size=200), limit=st.integers(min_value=1, max_value=100))
def test_clip_never_exceeds_the_limit(text: str, limit: int) -> None:
    out, cut = clip(text, limit)
    assert len(out) <= limit
    assert cut == (len(text) > limit)
    if not cut:
        assert out == text
    else:
        tail = (limit - 1) // 2
        head = limit - 1 - tail
        assert out == text[:head] + "…" + text[len(text) - tail :]


@given(
    start=st.datetimes(timezones=st.just(UTC), min_value=datetime(2000, 1, 1)),
    seconds=st.integers(min_value=-10_000, max_value=200_000),
)
def test_check_range_accepts_exactly_the_valid_spans(start: datetime, seconds: int) -> None:
    end = start + timedelta(seconds=seconds)
    limit = timedelta(hours=24)
    valid = 0 < seconds <= limit.total_seconds()
    if valid:
        check_range(start, end, limit)
    else:
        with pytest.raises(TimeRangeError):
            check_range(start, end, limit)
