"""The fault catalog is the benchmark's ground truth, so it is checked like code."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from benchmark.catalog import CATALOG_PATH, Catalog, Category, CodeChangeStep, load_catalog

REPO_ROOT = CATALOG_PATH.parent.parent
RULES = REPO_ROOT / "observability" / "prometheus" / "rules" / "demo-alerts.yml"


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return load_catalog()


def test_has_ten_scenarios(catalog: Catalog) -> None:
    assert len(catalog.scenarios) == 10


def test_at_least_two_bad_commits(catalog: Catalog) -> None:
    code_changes = [
        s for s in catalog.scenarios if any(isinstance(st, CodeChangeStep) for st in s.injection)
    ]
    assert len(code_changes) >= 2
    assert all(s.root_cause.category is Category.CODE_CHANGE for s in code_changes)


def test_every_expected_alert_is_a_real_rule(catalog: Catalog) -> None:
    rules = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    names = {rule["alert"] for group in rules["groups"] for rule in group["rules"]}
    assert {s.expected_alert.alertname for s in catalog.scenarios} <= names


def test_scenarios_cover_every_alert_and_several_categories(catalog: Catalog) -> None:
    assert {s.expected_alert.alertname for s in catalog.scenarios} == {
        "ServiceDown",
        "HighErrorRate",
        "HighLatency",
        "MemoryGrowth",
    }
    assert len({s.root_cause.category for s in catalog.scenarios}) >= 5


def test_get_unknown_scenario_names_known_ids(catalog: Catalog) -> None:
    with pytest.raises(KeyError, match="payments-error-rate"):
        catalog.get("nope")


def test_duplicate_ids_are_rejected(catalog: Catalog) -> None:
    data = catalog.model_dump(mode="json")
    data["scenarios"].append(data["scenarios"][0])
    with pytest.raises(ValidationError, match="unique"):
        Catalog.model_validate(data)


def test_unknown_fields_are_rejected() -> None:
    data = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    data["scenarios"][0]["root_cause"]["servce"] = "typo"
    with pytest.raises(ValidationError):
        Catalog.model_validate(data)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_bad_commit_patches_apply_cleanly(catalog: Catalog) -> None:
    for scenario in catalog.scenarios:
        for step in scenario.injection:
            if isinstance(step, CodeChangeStep):
                patch = Path(CATALOG_PATH.parent / step.patch)
                assert patch.is_file(), patch
                assert f"demo/services/{step.service}.py" in patch.read_text(encoding="utf-8")
                subprocess.run(  # noqa: S603
                    ["git", "apply", "--check", str(patch)],  # noqa: S607
                    cwd=REPO_ROOT,
                    check=True,
                )
