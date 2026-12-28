"""Test the actual SSM command with local Git repositories and a stand-in Makefile."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[2]


def config(path: str) -> dict[str, Any]:
    # BaseLoader keeps "on" as text and accepts CloudFormation's intrinsic tags.
    data = yaml.load((ROOT / path).read_text(), Loader=yaml.BaseLoader)  # noqa: S506
    assert isinstance(data, dict)
    return data


def test_only_successful_main_pushes_can_deploy() -> None:
    workflow = config(".github/workflows/deploy-ec2.yml")
    assert workflow["on"] == {
        "workflow_run": {
            "workflows": [config(".github/workflows/ci.yml")["name"]],
            "types": ["completed"],
            "branches": ["main"],
        }
    }
    job = workflow["jobs"]["deploy"]
    for clause in (
        "conclusion == 'success'",
        "event == 'push'",
        "head_repository.full_name == github.repository",
        "head_branch == 'main'",
        "head_sha == github.sha",
    ):
        assert f"github.event.workflow_run.{clause}" in job["if"]
    assert job["permissions"] == {"id-token": "write"}
    assert job["concurrency"]["cancel-in-progress"] == "false"
    assert job["env"]["COMMIT"] == "${{ github.event.workflow_run.head_sha }}"


def test_role_is_scoped_to_main_and_one_deployment_document_and_instance() -> None:
    template = config("deploy/ec2.yml")
    resources = template["Resources"]
    role = resources["DeployRole"]["Properties"]
    trust = role["AssumeRolePolicyDocument"]["Statement"][0]["Condition"]["StringEquals"]
    assert trust["token.actions.githubusercontent.com:sub"] == (
        "repo:${GitHubRepository}:ref:refs/heads/main"
    )
    assert trust["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"
    assert template["Parameters"]["GitHubRepository"]["Default"].count("@") == 2
    send, read = role["Policies"][0]["PolicyDocument"]["Statement"]
    assert send["Action"] == "ssm:SendCommand"
    assert {arn.split(":")[-1] for arn in send["Resource"]} == {
        "document/${DeployDocument}",
        "instance/${InstanceId}",
    }
    assert read["Action"] == "ssm:GetCommandInvocation"


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        text=True,
    ).strip()


@pytest.fixture
def vm(tmp_path: Path) -> Path:
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-b", "main")
    git(origin, "config", "user.name", "Test")
    git(origin, "config", "user.email", "test@example.org")
    (origin / ".gitignore").write_text(".env\n")
    (origin / "Makefile").write_text(
        "deploy-backup deploy-up deploy-reload deploy-smoke deploy-clean:\n"
        "\t@echo $@ $$(cat version) PUBLIC=$(PUBLIC) FIXES=$(FIXES) >> ../calls\n"
        '\t@test "$$(cat version):$@" != "new:$$(cat ../fail)"\n'
    )
    (tmp_path / "fail").write_text("")
    (origin / "version").write_text("old")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "previous deployment")
    git(tmp_path, "clone", str(origin), "vm")
    checkout = tmp_path / "vm"
    (checkout / ".env").write_text("EXAMPLE=keep")
    (origin / "version").write_text("new")
    (origin / "scripts").mkdir()
    script = Path("scripts/deploy_ec2.sh")
    (origin / script).write_bytes((ROOT / script).read_bytes())
    git(origin, "add", ".")
    git(origin, "commit", "-m", "tested deployment")
    return checkout


def deploy(vm: Path, target: str, public: str = "1", fixes: str = "0") -> int:
    document = config("deploy/ec2.yml")["Resources"]["DeployDocument"]["Properties"]
    command = document["Content"]["mainSteps"][0]["inputs"]["runCommand"][0]
    # Run the document as the test user, without SSM or root privileges.
    body = command.split("\n", 1)[1].removesuffix("DEPLOY\n")
    body = body.replace("${Checkout}", str(vm)).replace("{{ Commit }}", target)
    body = body.replace("${Public}", public).replace("${Fixes}", fixes)
    return subprocess.run(
        ["bash", "-se"],  # noqa: S607
        cwd=vm,
        input=body,
        text=True,
        check=False,
        timeout=15,
    ).returncode


@pytest.mark.parametrize(("public", "fixes"), [("1", "0"), ("0", "0"), ("1", "1")])
def test_deploy_exact_commit_with_selected_overlays(vm: Path, public: str, fixes: str) -> None:
    target = git(vm.parent / "origin", "rev-parse", "HEAD")
    assert deploy(vm, target, public, fixes) == 0
    assert git(vm, "rev-parse", "HEAD") == target
    assert (vm / ".env").read_text() == "EXAMPLE=keep"
    assert (vm.parent / "calls").read_text().splitlines() == [
        f"deploy-backup new PUBLIC={public.strip('0')} FIXES={fixes.strip('0')}",
        f"deploy-up new PUBLIC={public.strip('0')} FIXES={fixes.strip('0')}",
        "deploy-smoke new PUBLIC= FIXES=",
        "deploy-clean new PUBLIC= FIXES=",
    ]


def test_changed_monitoring_config_is_read_again(vm: Path) -> None:
    origin = vm.parent / "origin"
    (origin / "observability").mkdir()
    (origin / "observability" / "loki.yml").write_text("retention_period: 168h")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "keep logs for a week")
    assert deploy(vm, git(origin, "rev-parse", "HEAD")) == 0
    calls = [line.split()[0] for line in (vm.parent / "calls").read_text().splitlines()]
    assert calls == ["deploy-backup", "deploy-up", "deploy-reload", "deploy-smoke", "deploy-clean"]


def test_failed_cleanup_does_not_fail_or_roll_back_a_good_release(vm: Path) -> None:
    target = git(vm.parent / "origin", "rev-parse", "HEAD")
    (vm.parent / "fail").write_text("deploy-clean")
    assert deploy(vm, target) == 0
    assert git(vm, "rev-parse", "HEAD") == target
    assert (vm.parent / "calls").read_text().splitlines()[-1].startswith("deploy-clean new")


def test_cleanup_never_removes_volumes_or_tagged_images() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\ndeploy-clean:", 1)[1].split("\n\n", 1)[0].splitlines()[1:]
    assert recipe == [
        "\tdocker image prune --force",
        "\tdocker builder prune --all --force --max-used-space 1gb",
    ]


@pytest.mark.parametrize("failure", ["deploy-up", "deploy-smoke"])
def test_bad_release_restores_previous_checkout_but_fails_the_job(vm: Path, failure: str) -> None:
    old = git(vm, "rev-parse", "HEAD")
    (vm.parent / "fail").write_text(failure)
    assert deploy(vm, git(vm.parent / "origin", "rev-parse", "HEAD")) != 0
    assert git(vm, "rev-parse", "HEAD") == old
    assert (vm.parent / "calls").read_text().splitlines()[-2:] == [
        "deploy-up old PUBLIC=1 FIXES=",
        "deploy-smoke old PUBLIC= FIXES=",
    ]


def test_without_a_backup_nothing_is_deployed(vm: Path) -> None:
    old = git(vm, "rev-parse", "HEAD")
    (vm.parent / "fail").write_text("deploy-backup")
    assert deploy(vm, git(vm.parent / "origin", "rev-parse", "HEAD")) != 0
    assert git(vm, "rev-parse", "HEAD") == old
    assert (vm.parent / "calls").read_text().splitlines() == ["deploy-backup new PUBLIC=1 FIXES="]


def test_stale_ci_and_dirty_checkout_do_not_touch_services(vm: Path) -> None:
    assert deploy(vm, git(vm, "rev-parse", "HEAD")) != 0
    (vm / "version").write_text("local edits")
    assert deploy(vm, git(vm.parent / "origin", "rev-parse", "HEAD")) != 0
    assert (vm / "version").read_text() == "local edits"
    assert not (vm.parent / "calls").exists()
