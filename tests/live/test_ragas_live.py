"""RAGAS on runbook retrieval and a live answer (IP-20, nightly only).

The retriever is the one the agents use (hybrid search, then rerank, ADR-0019). A Groq model
answers from the top sections and a Groq judge scores:

- Context precision: the sections labelled relevant in retrieval_queries.yaml rank first.
- Faithfulness: the answer says nothing the retrieved sections do not.

RAGAS is not a project dependency; the nightly workflow adds it with ``uv run --with``.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from benchmark.retrieval_eval import corpus, default_retriever, load_queries
from incidentpilot.config import Settings
from incidentpilot.domain.llm import LLMRequest, LLMTask, Message
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.retrieval import Document
from tests.live.evals import JUDGE_MODEL, judge_connection

ragas_llms = pytest.importorskip("ragas.llms")
ragas_metrics = pytest.importorskip("ragas.metrics.collections")
openai = pytest.importorskip("openai")

pytestmark = pytest.mark.timeout(600)

QUERIES = 5
TOP_K = 3
PRECISION_MIN = 0.6
FAITHFULNESS_MIN = 0.7


@pytest.fixture
def judge(settings: Settings) -> object:
    key, base_url = judge_connection(settings)
    client = openai.AsyncOpenAI(api_key=key, base_url=base_url)
    return ragas_llms.llm_factory(JUDGE_MODEL, client=client)


class Answer(BaseModel):
    answer: str


async def answer(llm: LLMClient, question: str, sections: list[Document]) -> str:
    context = "\n\n".join(f"[{d.id}] {d.title}\n{d.text}" for d in sections)
    reply = await llm.complete(
        LLMRequest[Answer](
            task=LLMTask.SUMMARIZE,
            messages=(
                Message(
                    role="system",
                    content=(
                        "Answer the on-call engineer's question using only the runbook "
                        "sections given. If they do not answer it, say so."
                    ),
                ),
                Message(role="user", content=f"Sections:\n{context}\n\nQuestion: {question}"),
            ),
            schema=Answer,
            max_tokens=400,
            temperature=0,
        )
    )
    return reply.value.answer


async def test_runbook_retrieval_and_answers(llm: LLMClient, judge: object) -> None:
    retriever = default_retriever()
    documents = corpus()
    by_id = {d.id: d for d in documents}
    await retriever.add(documents)
    precision = ragas_metrics.ContextPrecisionWithReference(llm=judge)
    faithfulness = ragas_metrics.Faithfulness(llm=judge)

    precisions: list[float] = []
    faithful: list[float] = []
    for labelled in load_queries()[:QUERIES]:
        found = await retriever.search(labelled.query, limit=TOP_K)
        sections = [r.document for r in found]
        contexts = [d.text for d in sections]
        best = max(labelled.relevant, key=lambda doc_id: labelled.relevant[doc_id])
        reference = by_id[best].text

        scored = await precision.ascore(
            user_input=labelled.query, reference=reference, retrieved_contexts=contexts
        )
        precisions.append(float(scored.value))

        response = await answer(llm, labelled.query, sections)
        scored = await faithfulness.ascore(
            user_input=labelled.query, response=response, retrieved_contexts=contexts
        )
        faithful.append(float(scored.value))

    mean_precision = sum(precisions) / len(precisions)
    mean_faithful = sum(faithful) / len(faithful)
    assert mean_precision >= PRECISION_MIN, f"context precision {precisions}"
    assert mean_faithful >= FAITHFULNESS_MIN, f"faithfulness {faithful}"
