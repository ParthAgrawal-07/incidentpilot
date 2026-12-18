"""DeepEval on a live logs agent run (IP-20, nightly only).

The tools are scripted, so the only thing that changes from night to night is the model. Two
metrics, judged by a Groq model:

- Faithfulness: every claim in the findings must follow from the evidence the agent kept.
- Root cause (G-Eval): the findings must name the bad fee value as the cause of the 500s.

DeepEval is not a project dependency; the nightly workflow adds it with ``uv run --with``.
"""

from __future__ import annotations

import pytest

from incidentpilot.config import Settings
from incidentpilot.domain.ports.llm_client import LLMClient
from tests.live.evals import JUDGE_MODEL, QUESTION, judge_connection, run_logs_agent

deepeval_metrics = pytest.importorskip("deepeval.metrics")
deepeval_models = pytest.importorskip("deepeval.models")
deepeval_cases = pytest.importorskip("deepeval.test_case")

pytestmark = pytest.mark.timeout(300)

LINES = (
    "ERROR POST /charge failed: fee_fraction must be below 1 (got 1.5)",
    "ERROR POST /charge failed: fee_fraction must be below 1 (got 1.5)",
    "WARN payments config reloaded: fee_fraction=1.5",
    "INFO GET /health ok",
)
EXPECTED = (
    "Payments returns 500 because fee_fraction was set to 1.5, which fails validation on "
    "every charge. The config reload that set it is the likely cause."
)
FAITHFULNESS_MIN = 0.7
ROOT_CAUSE_MIN = 0.6


@pytest.fixture
def judge(settings: Settings) -> object:
    key, base_url = judge_connection(settings)
    return deepeval_models.LocalModel(
        model=JUDGE_MODEL, api_key=key, base_url=base_url, temperature=0
    )


async def test_findings_are_faithful_and_name_the_root_cause(llm: LLMClient, judge: object) -> None:
    result = await run_logs_agent(llm, LINES)
    assert result.findings, "the agent kept no findings"

    case = deepeval_cases.LLMTestCase(
        input=QUESTION,
        actual_output="\n".join(f.claim for f in result.findings),
        expected_output=EXPECTED,
        retrieval_context=[e.summary for e in result.evidence],
    )
    faithfulness = deepeval_metrics.FaithfulnessMetric(
        threshold=FAITHFULNESS_MIN, model=judge, async_mode=True
    )
    root_cause = deepeval_metrics.GEval(
        name="Root cause",
        criteria=(
            "Does the actual output name the same root cause as the expected output? "
            "Wording may differ; a vaguer or different cause scores low."
        ),
        evaluation_params=[
            deepeval_cases.SingleTurnParams.ACTUAL_OUTPUT,
            deepeval_cases.SingleTurnParams.EXPECTED_OUTPUT,
        ],
        model=judge,
        threshold=ROOT_CAUSE_MIN,
        async_mode=True,
    )

    await faithfulness.a_measure(case)
    await root_cause.a_measure(case)

    assert faithfulness.score >= FAITHFULNESS_MIN, faithfulness.reason
    assert root_cause.score >= ROOT_CAUSE_MIN, root_cause.reason
