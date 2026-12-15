import json
from pathlib import Path

import pytest

from tools.mutation_score import main, score


def test_timeouts_count_as_detected_and_skipped_are_ignored() -> None:
    value, detected, considered = score(
        {"killed": 6, "timeout": 2, "survived": 2, "skipped": 5, "total": 15}
    )
    assert (detected, considered) == (8, 10)
    assert value == pytest.approx(80.0)


def test_no_mutants_is_a_perfect_score() -> None:
    assert score({"total": 0})[0] == 100.0


@pytest.mark.parametrize(("minimum", "exit_code"), [(80, 0), (80.1, 1)])
def test_gate(tmp_path: Path, minimum: float, exit_code: int) -> None:
    stats = tmp_path / "stats.json"
    stats.write_text(json.dumps({"killed": 8, "survived": 2, "total": 10}))
    assert main([str(stats), "--min", str(minimum)]) == exit_code
