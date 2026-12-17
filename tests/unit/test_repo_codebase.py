"""RepoCodebase reads what a fix may change and what its tests need (IP-16)."""

from __future__ import annotations

from pathlib import Path

import pytest

from incidentpilot.adapters.codebase import CONFTEST, PYTEST_INI, RepoCodebase

ROOT = Path(__file__).resolve().parents[2]


def write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    write(
        tmp_path,
        {
            "demo/__init__.py": "",
            "demo/services/__init__.py": "",
            "demo/services/payments.py": "def charge(): ...\n",
            "demo/services/orders.py": "def order(): ...\n",
            "demo/common/__init__.py": "",
            "demo/common/db.py": "POOL = 5\n",
            "demo/services/__pycache__/payments.cpython-312.py": "junk",
            "tests/__init__.py": "",
            "tests/support/__init__.py": "",
            "tests/support/demo_fixtures.py": "",
            "tests/support/fixes.py": "not for the sandbox",
            "tests/demo/test_payments.py": "def test(): pass\n",
            "tests/demo/test_integration.py": "needs docker",
            "src/incidentpilot/secret.py": "not for the sandbox",
            "README.md": "not python",
        },
    )
    return tmp_path


async def test_a_workspace_holds_the_demo_code_and_tests_and_nothing_else(repo: Path) -> None:
    space = await RepoCodebase(repo).workspace("payments")
    assert space is not None
    assert space.service == "payments"
    assert set(space.files) == {
        "demo/__init__.py",
        "demo/services/__init__.py",
        "demo/services/payments.py",
        "demo/services/orders.py",
        "demo/common/__init__.py",
        "demo/common/db.py",
        "tests/__init__.py",
        "tests/support/__init__.py",
        "tests/support/demo_fixtures.py",
        "tests/demo/test_payments.py",
        "conftest.py",
        "pytest.ini",
    }
    assert space.files["conftest.py"] == CONFTEST
    assert space.files["pytest.ini"] == PYTEST_INI
    assert space.files["demo/common/db.py"] == "POOL = 5\n"


async def test_a_fix_may_change_only_the_service_and_shared_code(repo: Path) -> None:
    space = await RepoCodebase(repo).workspace("payments")
    assert space is not None
    assert space.editable == ("demo/services/payments.py", "demo/common/db.py")
    assert space.shown == space.editable
    assert space.test_command[-1] == "tests/demo"


@pytest.mark.parametrize("service", ["billing", "Payments", "../payments", "pay ments", ""])
async def test_unknown_or_odd_service_names_have_no_workspace(repo: Path, service: str) -> None:
    assert await RepoCodebase(repo).workspace(service) is None


async def test_symlinks_out_of_the_repository_are_not_read(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside-secret.py"
    outside.write_text("SECRET = 1\n")
    (repo / "demo/common/leak.py").symlink_to(outside)
    space = await RepoCodebase(repo).workspace("payments")
    assert space is not None
    assert "demo/common/leak.py" not in space.files


async def test_a_huge_file_is_refused(repo: Path) -> None:
    (repo / "demo/common/big.py").write_text("x = 1\n" * 50_000)
    with pytest.raises(ValueError, match="too big"):
        await RepoCodebase(repo).workspace("payments")


async def test_the_real_demo_services_have_workspaces() -> None:
    codebase = RepoCodebase(ROOT)
    for service in ("payments", "orders", "inventory"):
        space = await codebase.workspace(service)
        assert space is not None, service
        assert f"demo/services/{service}.py" in space.editable
        assert "tests/support/demo_fixtures.py" in space.files
