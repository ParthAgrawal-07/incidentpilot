"""The retrieval evaluation (IP-18): 30 labelled queries, every label in the corpus, sane scores."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from benchmark.retrieval_eval import (
    VARIANTS,
    LabelledQuery,
    Score,
    check_labels,
    corpus,
    load_incidents,
    load_queries,
    main,
    table,
)
from incidentpilot.retrieval import Document


def test_thirty_labelled_queries_with_graded_labels() -> None:
    queries = load_queries()
    assert len(queries) == 30
    assert len({q.query for q in queries}) == 30
    for labelled in queries:
        assert labelled.relevant
        assert set(labelled.relevant.values()) <= {1, 2}
        assert 2 in labelled.relevant.values(), labelled.query


def test_the_corpus_holds_every_runbook_section_and_past_incident() -> None:
    documents = corpus()
    kinds = Counter(d.kind for d in documents)
    assert kinds["incident"] == len(load_incidents()) == 12
    assert kinds["runbook"] >= 40
    assert len({d.id for d in documents}) == len(documents)
    check_labels(documents, load_queries())


def test_a_label_missing_from_the_corpus_is_refused() -> None:
    queries = [LabelledQuery("disk", {"runbook:nope#check": 2})]
    with pytest.raises(ValueError, match="labelled documents not in the corpus: runbook:nope"):
        check_labels([Document("a", "runbook", "t", "x")], queries)


def test_table_formats_one_row_per_variant() -> None:
    rows = table([Score("hybrid (RRF)", 0.75, 0.7, 30)], 5).splitlines()
    assert rows == [
        "| Retrieval | Recall@5 | NDCG@5 |",
        "| --- | --- | --- |",
        "| hybrid (RRF) | 0.750 | 0.700 |",
    ]


def test_the_command_scores_every_variant_and_writes_the_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "reports" / "retrieval-eval.json"
    assert main(["--out", str(out)]) == 0
    printed = capsys.readouterr().out
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["k"] == 5
    assert report["queries"] == 30
    assert [s["variant"] for s in report["scores"]] == [v.name for v in VARIANTS]
    for score in report["scores"]:
        assert 0.0 <= score["ndcg"] <= 1.0
        assert 0.0 <= score["recall"] <= 1.0
        assert score["variant"] in printed
    by_name = {s["variant"]: s for s in report["scores"]}
    # Fusing both searches should not do worse than the better single search on Recall@5.
    single = max(by_name["vector only"]["recall"], by_name["keyword only"]["recall"])
    assert by_name["hybrid (RRF)"]["recall"] >= single
