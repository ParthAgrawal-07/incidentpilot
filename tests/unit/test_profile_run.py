"""The offline profiling run (IP-24) drives the real pipeline with a scripted model."""

from __future__ import annotations

import json

import pytest

from tools.profile_run import main


def test_one_offline_run_succeeds_and_counts_prompt_tokens(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--runs", "1", "--json", "--optimizations", ""]) == 0
    out = capsys.readouterr().out
    runs = json.loads(out[: out.index("]") + 1])
    assert runs[0]["status"] == "succeeded"
    assert runs[0]["findings"] > 0
    assert runs[0]["llm_calls"] >= 3  # planner, investigators, critic
    assert runs[0]["prompt_tokens_est"] == runs[0]["prompt_chars"] // 4


def test_a_doubtful_symptom_costs_no_follow_up_once_the_metrics_confirm_the_cause(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ADR-0044: the critic finds the orders claims unsupported, but the payments cause is
    already backed by the metrics, so no follow-up steps or recheck are added."""
    assert main(["--runs", "1", "--json", "--optimizations", "", "--doubt"]) == 0
    out = capsys.readouterr().out
    run = json.loads(out[: out.index("]") + 1])[0]
    assert run["status"] == "succeeded"
    assert run["steps"] == 6  # the planned five and the critic, nothing added
    assert run["llm_calls"] == 7
