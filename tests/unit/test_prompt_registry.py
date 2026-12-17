"""PromptRegistry: versioned prompt files, loaded by name."""

from pathlib import Path

import pytest

from incidentpilot.agents.prompts import (
    Prompt,
    PromptNotFoundError,
    PromptRegistry,
    PromptRenderError,
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "planner").mkdir()
    (tmp_path / "planner" / "v1.md").write_text("Plan at most $max_steps steps.\n")
    (tmp_path / "planner" / "v2.md").write_text("Plan for $service, at most $max_steps.\n")
    (tmp_path / "planner" / "v10.md").write_text("Ten: $max_steps\n")
    (tmp_path / "planner" / "notes.txt").write_text("not a prompt")
    (tmp_path / "planner" / "draft.md").write_text("not versioned")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "v1.md").write_text("Costs $$5 to run.\n")
    return tmp_path


def test_latest_version_by_number_not_by_text(root: Path) -> None:
    prompt = PromptRegistry(root).get("planner")
    assert prompt.name == "planner"
    assert prompt.version == 10
    assert prompt.ref == "planner/v10"
    assert prompt.text == "Ten: $max_steps\n"


def test_a_pinned_version(root: Path) -> None:
    prompt = PromptRegistry(root).get("planner", version=2)
    assert prompt.ref == "planner/v2"


def test_versions_lists_only_versioned_markdown(root: Path) -> None:
    registry = PromptRegistry(root)
    assert registry.versions("planner") == (1, 2, 10)
    assert registry.versions("logs") == (1,)
    assert registry.versions("missing") == ()


def test_render_fills_placeholders(root: Path) -> None:
    prompt = PromptRegistry(root).get("planner", version=2)
    assert prompt.render(service="payments", max_steps="6") == "Plan for payments, at most 6.\n"
    assert PromptRegistry(root).get("logs").render() == "Costs $5 to run.\n"


def test_render_refuses_a_missing_placeholder(root: Path) -> None:
    prompt = PromptRegistry(root).get("planner", version=2)
    with pytest.raises(PromptRenderError, match=r"planner/v2 needs a value for 'service'"):
        prompt.render(max_steps="6")


def test_unknown_prompt_or_version(root: Path) -> None:
    registry = PromptRegistry(root)
    with pytest.raises(PromptNotFoundError, match="no prompt named 'missing'"):
        registry.get("missing")
    with pytest.raises(PromptNotFoundError, match=r"no version 3 of prompt 'planner'"):
        registry.get("planner", version=3)


@pytest.mark.parametrize("name", ["../planner", "planner/v1", "", "Planner", "."])
def test_names_cannot_escape_the_prompt_folder(root: Path, name: str) -> None:
    with pytest.raises(PromptNotFoundError):
        PromptRegistry(root).get(name)


def test_prompts_are_cached(root: Path) -> None:
    registry = PromptRegistry(root)
    first = registry.get("planner", version=1)
    (root / "planner" / "v1.md").write_text("changed")
    assert registry.get("planner", version=1) is first


def test_packaged_prompts_load_by_default() -> None:
    prompt = PromptRegistry().get("planner")
    assert prompt.ref == "planner/v2"
    assert "$max_steps" in prompt.text
    assert isinstance(prompt, Prompt)
