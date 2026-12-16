"""The runbooks in runbooks/ and the keyword search over them."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from incidentpilot.mcp_servers.repo_runbook import (
    KeywordRunbookSearch,
    RunbookFormatError,
    load_runbooks,
    parse_runbook,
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
def test_alert_and_category_find_the_right_runbook(scenario: dict[str, object]) -> None:
    root_cause = scenario["root_cause"]
    alert = scenario["expected_alert"]
    assert isinstance(root_cause, dict)
    assert isinstance(alert, dict)
    hits = KeywordRunbookSearch.from_dir(RUNBOOKS).search(
        f"{alert['alertname']} {root_cause['category']}", 3
    )
    assert hits[0].section.category == root_cause["category"]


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
    def test_rare_words_and_labels_weigh_more(self) -> None:
        sections = parse_runbook(
            "a", "# Disk full\nCategory: resource\n## S\ndisk disk disk the service\n"
        ) + parse_runbook("b", "# Other\nCategory: config\n## S\nservice service service\n")
        index = KeywordRunbookSearch(sections)
        assert [h.section.runbook_id for h in index.search("disk service", 5)] == ["a", "b"]

    def test_stop_words_and_unknown_words_score_nothing(self) -> None:
        index = KeywordRunbookSearch(parse_runbook("a", "# T\nCategory: x\n## S\nthe and\n"))
        assert index.search("the and zebra", 5) == []

    def test_ties_keep_order_and_limit_applies(self) -> None:
        sections = [
            *parse_runbook("a", "# T\nCategory: x\n## S\nword\n"),
            *parse_runbook("b", "# T\nCategory: x\n## S\nword\n"),
        ]
        hits = KeywordRunbookSearch(sections).search("word", 1)
        assert [h.section.runbook_id for h in hits] == ["a"]
