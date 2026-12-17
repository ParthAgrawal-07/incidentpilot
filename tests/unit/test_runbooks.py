"""The runbooks in runbooks/ and the keyword search over them."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from incidentpilot.mcp_servers.repo_runbook import (
    CachedRunbooks,
    HybridRunbookSearch,
    KeywordRunbookSearch,
    RunbookFormatError,
    load_runbooks,
    parse_runbook,
    section_document,
    section_id,
)

ROOT = Path(__file__).parents[2]
RUNBOOKS = ROOT / "runbooks"
SECTIONS = ["Symptoms", "Check", "Likely causes", "Fix", "Verify"]
SCENARIOS = yaml.safe_load((ROOT / "benchmark/faults.yaml").read_text())["scenarios"]
ALERT_RULES = (ROOT / "observability/prometheus/rules/demo-alerts.yml").read_text()


def runbook_files() -> list[Path]:
    return sorted(p for p in RUNBOOKS.glob("*.md") if p.name != "README.md")


def test_eight_to_ten_runbooks() -> None:
    assert 8 <= len(runbook_files()) <= 10


@pytest.mark.parametrize("path", runbook_files(), ids=lambda p: p.stem)
def test_every_runbook_has_the_same_shape(path: Path) -> None:
    sections = parse_runbook(path.stem, path.read_text(encoding="utf-8"))
    assert [s.heading for s in sections] == SECTIONS
    assert all(s.text for s in sections)
    for alert in sections[0].alerts:
        assert re.search(rf"alert: {alert}\b", ALERT_RULES), f"{alert} is not an alert rule"


def test_every_fault_category_has_a_runbook() -> None:
    categories = {s.category for s in load_runbooks(RUNBOOKS)}
    assert {s["root_cause"]["category"] for s in SCENARIOS} <= categories


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["id"])
@pytest.mark.parametrize("search", [KeywordRunbookSearch, HybridRunbookSearch])
async def test_alert_and_category_find_the_right_runbook(
    scenario: dict[str, object], search: type[KeywordRunbookSearch | HybridRunbookSearch]
) -> None:
    root_cause = scenario["root_cause"]
    alert = scenario["expected_alert"]
    assert isinstance(root_cause, dict)
    assert isinstance(alert, dict)
    hits = await search.from_dir(RUNBOOKS).search(
        f"{alert['alertname']} {root_cause['category']}", 3
    )
    categories = [h.section.category for h in hits]
    if search is KeywordRunbookSearch:
        assert categories[0] == root_cause["category"]
    else:
        # The lexical reranker weighs the alert's own runbook (HighErrorRate) close to the
        # category's, so hybrid search is only held to the top 3 here (ADR-0019).
        assert root_cause["category"] in categories


class TestParsing:
    def test_sections_and_metadata(self) -> None:
        text = (
            "# Title\n\nAlerts: A, B\nCategory: config\n\n## First part\none\n\n## Fix it!\ntwo\n"
        )
        first, second = parse_runbook("rb", text)
        assert (first.title, first.category, first.alerts) == ("Title", "config", ("A", "B"))
        assert (first.heading, first.anchor, first.text) == ("First part", "first-part", "one")
        assert second.anchor == "fix"

    def test_no_alerts_line(self) -> None:
        (section,) = parse_runbook("rb", "# T\nCategory: x\n## S\nbody\n")
        assert section.alerts == ()

    def test_punctuation_only_heading(self) -> None:
        (section,) = parse_runbook("rb", "# T\nCategory: x\n## ???\nbody\n")
        assert section.anchor == "section"

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("", "first line must be"),
            ("Title\n", "first line must be"),
            ("# T\n## S\nbody\n", "needs a 'Category:'"),
            ("# T\nCategory: x\n", "needs a 'Category:'"),
        ],
    )
    def test_format_errors(self, text: str, message: str) -> None:
        with pytest.raises(RunbookFormatError, match=message):
            parse_runbook("rb", text)


class TestKeywordSearch:
    async def test_rare_words_and_labels_weigh_more(self) -> None:
        sections = parse_runbook(
            "a", "# Disk full\nCategory: resource\n## S\ndisk disk disk the service\n"
        ) + parse_runbook("b", "# Other\nCategory: config\n## S\nservice service service\n")
        index = KeywordRunbookSearch(sections)
        assert [h.section.runbook_id for h in await index.search("disk service", 5)] == ["a", "b"]

    async def test_stop_words_and_unknown_words_score_nothing(self) -> None:
        index = KeywordRunbookSearch(parse_runbook("a", "# T\nCategory: x\n## S\nthe and\n"))
        assert await index.search("the and zebra", 5) == []

    async def test_ties_keep_order_and_limit_applies(self) -> None:
        sections = [
            *parse_runbook("a", "# T\nCategory: x\n## S\nword\n"),
            *parse_runbook("b", "# T\nCategory: x\n## S\nword\n"),
        ]
        hits = await KeywordRunbookSearch(sections).search("word", 1)
        assert [h.section.runbook_id for h in hits] == ["a"]


class TestHybridSearch:
    def test_a_section_document_carries_its_labels_and_place(self) -> None:
        [section] = parse_runbook(
            "disk", "# Disk full\nAlerts: DiskFull\nCategory: resource\n## Check\ndf -h\n"
        )
        document = section_document(section)
        assert document.id == section_id(section) == "runbook:disk#check"
        assert document.kind == "runbook"
        assert document.title == "Disk full: Check"
        assert document.text == "Alerts: DiskFull. Category: resource.\ndf -h"
        assert dict(document.metadata) == {"runbook_id": "disk", "anchor": "check"}

    async def test_it_finds_a_runbook_by_meaning_and_scores_between_0_and_1(self) -> None:
        index = HybridRunbookSearch.from_dir(RUNBOOKS)
        hits = await index.search("pods restarted after resident memory kept climbing", 3)
        assert hits[0].section.runbook_id == "memory-growth"
        assert all(0.0 <= h.score <= 1.0 for h in hits)
        again = await index.search("memory growth", 1)
        assert again[0].section.runbook_id == "memory-growth"

    async def test_nothing_matches_an_empty_query(self) -> None:
        index = HybridRunbookSearch(parse_runbook("a", "# T\nCategory: x\n## S\nword\n"))
        assert await index.search("the and", 5) == []


class TestCachedRunbooks:
    def write(self, directory: Path, name: str, body: str) -> None:
        (directory / f"{name}.md").write_text(f"# {name}\nCategory: x\n## S\n{body}\n")

    def test_the_search_is_rebuilt_only_when_a_runbook_changes(self, tmp_path: Path) -> None:
        self.write(tmp_path, "a", "word")
        cached = CachedRunbooks(tmp_path, KeywordRunbookSearch)
        first = cached()
        assert cached() is first
        self.write(tmp_path, "b", "other")
        second = cached()
        assert second is not first
        assert isinstance(second, KeywordRunbookSearch)
        assert {s.runbook_id for s in second.sections} == {"a", "b"}
        (tmp_path / "a.md").unlink()
        assert {s.runbook_id for s in cached().sections} == {"b"}  # type: ignore[attr-defined]
