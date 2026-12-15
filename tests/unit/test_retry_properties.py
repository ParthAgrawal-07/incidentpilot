"""Property-based tests (Hypothesis) for retry delays."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.orchestrator import RetryPolicy

pytestmark = pytest.mark.property

policies = st.builds(
    RetryPolicy,
    base_delay_s=st.floats(0, 5),
    multiplier=st.floats(1, 4),
    max_delay_s=st.floats(0, 60),
)


@given(policy=policies, attempt=st.integers(1, 30), draw=st.floats(0, 1, exclude_max=True))
def test_delay_is_never_negative_and_never_above_the_cap(
    policy: RetryPolicy, attempt: int, draw: float
) -> None:
    delay = policy.delay(attempt, lambda: draw)
    assert 0 <= delay <= policy.max_delay_s
    assert delay <= policy.ceiling(attempt)


@given(policy=policies, attempt=st.integers(1, 30))
def test_ceiling_never_shrinks_with_more_attempts(policy: RetryPolicy, attempt: int) -> None:
    assert policy.ceiling(attempt + 1) >= policy.ceiling(attempt)
