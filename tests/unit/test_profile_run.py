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
