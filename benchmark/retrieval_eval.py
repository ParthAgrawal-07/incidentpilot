"""Retrieval evaluation (IP-18): Recall@5 and NDCG@5 over 30 labelled queries.

python -m benchmark.retrieval_eval            # table on stdout, JSON in reports/
python -m benchmark.retrieval_eval --k 3

The corpus is every runbook section (runbooks/) and the synthetic past incidents in
benchmark/past_incidents.yaml, in one index. Each query is answered four ways: vector search
alone, keyword search alone, both fused with reciprocal rank fusion, and fused then reranked
(the default used by the agents).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from incidentpilot.adapters.incident_memory import incident_document
from incidentpilot.domain.memory import PastIncident
from incidentpilot.mcp_servers.repo_runbook import load_runbooks, section_document
from incidentpilot.retrieval import (
    Document,
    HashingEmbedder,
    HybridRetriever,
    InMemoryIndex,
    LexicalReranker,
    Mode,
    ndcg_at_k,
    recall_at_k,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
QUERIES_PATH = REPO_ROOT / "benchmark" / "retrieval_queries.yaml"
INCIDENTS_PATH = REPO_ROOT / "benchmark" / "past_incidents.yaml"
RUNBOOKS_DIR = REPO_ROOT / "runbooks"


@dataclass(frozen=True)
class LabelledQuery:
    query: str
    relevant: Mapping[str, int]


@dataclass(frozen=True)
class Variant:
    name: str
    mode: Mode
    rerank: bool


VARIANTS = (
    Variant("vector only", "vector", rerank=False),
    Variant("keyword only", "keyword", rerank=False),
    Variant("hybrid (RRF)", "hybrid", rerank=False),
    Variant("hybrid (RRF + rerank)", "hybrid", rerank=True),
)


@dataclass(frozen=True)
class Score:
    variant: str
    recall: float
    ndcg: float
    queries: int
    median_ms: float = 0.0


def load_queries(path: Path = QUERIES_PATH) -> list[LabelledQuery]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["queries"]
    return [
        LabelledQuery(q["query"], {str(k): int(v) for k, v in q["relevant"].items()}) for q in raw
    ]


def load_incidents(path: Path = INCIDENTS_PATH) -> list[PastIncident]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["incidents"]
    return [
        PastIncident(
            id=f"incident:{item['id']}",
            alert=item["alert"],
            service=item["service"],
            summary=item["summary"],
            root_cause=item["root_cause"],
        )
        for item in raw
    ]


def corpus(runbooks: Path = RUNBOOKS_DIR, incidents: Path = INCIDENTS_PATH) -> list[Document]:
    """Runbook sections and past incidents, as indexed documents."""
    return [section_document(s) for s in load_runbooks(runbooks)] + [
        incident_document(i) for i in load_incidents(incidents)
    ]


def default_retriever() -> HybridRetriever:
    return HybridRetriever(InMemoryIndex(), HashingEmbedder(), LexicalReranker())


async def evaluate(
    retriever: HybridRetriever,
    queries: Sequence[LabelledQuery],
    k: int = 5,
    variants: Sequence[Variant] = VARIANTS,
) -> list[Score]:
    """Mean Recall@k and NDCG@k of each variant over the queries (documents already added)."""
    scores = []
    for variant in variants:
        recalls, ndcgs = [], []
        timings = []
        for labelled in queries:
            start = time.perf_counter()
            found = await retriever.search(
                labelled.query, k, mode=variant.mode, rerank=variant.rerank
            )
            timings.append(1000 * (time.perf_counter() - start))
            ranked = [r.document.id for r in found]
            recalls.append(recall_at_k(ranked, labelled.relevant, k))
            ndcgs.append(ndcg_at_k(ranked, labelled.relevant, k))
        scores.append(
            Score(
                variant.name,
                statistics.fmean(recalls),
                statistics.fmean(ndcgs),
                len(queries),
                statistics.median(timings),
            )
        )
    return scores


def table(scores: Sequence[Score], k: int) -> str:
    lines = [f"| Retrieval | Recall@{k} | NDCG@{k} |", "| --- | --- | --- |"]
    lines += [f"| {s.variant} | {s.recall:.3f} | {s.ndcg:.3f} |" for s in scores]
    return "\n".join(lines)


def check_labels(documents: Sequence[Document], queries: Sequence[LabelledQuery]) -> None:
    """Every labelled id must be in the corpus, or a typo would quietly lower the scores."""
    ids = {d.id for d in documents}
    unknown = sorted({i for q in queries for i in q.relevant} - ids)
    if unknown:
        msg = f"labelled documents not in the corpus: {', '.join(unknown)}"
        raise ValueError(msg)


async def run(k: int, out: Path | None, kind: str | None = None) -> list[Score]:
    documents, queries = corpus(), load_queries()
    if kind:
        documents = [d for d in documents if d.kind == kind]
        queries = [q for q in queries if all(key.startswith(kind + ":") for key in q.relevant)]
    check_labels(documents, queries)
    retriever = default_retriever()
    await retriever.add(documents)
    scores = await evaluate(retriever, queries, k)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "k": k,
            "kind": kind or "combined",
            "documents": len(documents),
            "queries": len(queries),
            "embedder": "HashingEmbedder(256)",
            "reranker": "LexicalReranker",
            "scores": [asdict(s) for s in scores],
        }
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return scores


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--k", type=int, default=5, help="cut-off for Recall@k and NDCG@k")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "reports" / "retrieval-eval.json")
    parser.add_argument("--kind", choices=["runbook", "incident"], help="Only evaluate this corpus")
    args = parser.parse_args(argv)
    scores = asyncio.run(run(args.k, args.out, args.kind))
    print(table(scores, args.k))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
