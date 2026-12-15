import pytest

from incidentpilot.orchestrator import RetryPolicy


def test_ceiling_doubles_then_caps() -> None:
    policy = RetryPolicy(base_delay_s=0.5, multiplier=2, max_delay_s=3)
    assert [policy.ceiling(n) for n in range(1, 6)] == [0.5, 1.0, 2.0, 3.0, 3.0]


def test_delay_is_random_fraction_of_ceiling() -> None:
    policy = RetryPolicy(base_delay_s=1, multiplier=3, max_delay_s=100)
    assert policy.delay(3, lambda: 0.25) == 0.25 * 9
    assert policy.delay(3, lambda: 0.0) == 0.0


def test_defaults() -> None:
    assert RetryPolicy() == RetryPolicy(base_delay_s=0.5, multiplier=2.0, max_delay_s=10.0)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"base_delay_s": -1}, "negative"),
        ({"max_delay_s": -0.1}, "negative"),
        ({"multiplier": 0.5}, "at least 1"),
    ],
)
def test_invalid_policy_is_rejected(kwargs: dict[str, float], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        RetryPolicy(**kwargs)


def test_attempts_count_from_one() -> None:
    with pytest.raises(ValueError, match="from 1"):
        RetryPolicy().ceiling(0)


def test_multiplier_of_one_means_constant_ceiling() -> None:
    policy = RetryPolicy(base_delay_s=2, multiplier=1, max_delay_s=10)
    assert {policy.ceiling(n) for n in range(1, 5)} == {2}
