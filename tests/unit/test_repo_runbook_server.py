"""The Repo/Runbook MCP server, called through a real MCP client against a small git repo."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from tests.support.repo import NOW, T0, DemoRepo, build_demo_repo, make_repo_server


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> DemoRepo:
    return build_demo_repo(tmp_path_factory.mktemp("repo"))


async def call(server: Any, tool: str, args: dict[str, Any]) -> Any:
    async with Client(server) as client:
        return await client.call_tool(tool, args)


async def ok(server: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = await call(server, tool, args)
    assert not result.is_error, result.content
    return dict(result.structured_content)


async def failed(server: Any, tool: str, args: dict[str, Any]) -> str:
    result = await call(server, tool, args)
    assert result.is_error
    return " ".join(block.text for block in result.content)


SINCE = (T0 - timedelta(minutes=1)).isoformat()


class TestRecentCommits:
    async def test_service_and_shared_commits_newest_first(self, demo: DemoRepo) -> None:
        out = await ok(
            make_repo_server(demo.root), "recent_commits", {"service": "payments", "since": SINCE}
        )
        assert [c["sha"] for c in out["items"]] == [
            demo.shas["shared"],
            demo.shas["fee"],
            demo.shas["initial"],
        ]
        assert out["paths"] == ["demo/services/payments.py", "demo/common"]
        fee = out["items"][1]
        assert fee["citation_id"] == f"commit:{demo.shas['fee']}"
        assert fee["subject"] == "refactor(payments): store fee as a fraction"
        assert fee["files"] == ["demo/services/payments.py"]
        assert fee["author"] == "Dev One"
        assert fee["summary"].startswith(f"{fee['short_sha']} refactor(payments)")
        assert out["truncated"] is False

    async def test_since_filters(self, demo: DemoRepo) -> None:
        since = (T0 + timedelta(minutes=90)).isoformat()
        out = await ok(
            make_repo_server(demo.root), "recent_commits", {"service": "orders", "since": since}
        )
        assert [c["sha"] for c in out["items"]] == [demo.shas["orders"], demo.shas["shared"]]
        assert out["items"][0]["files"] == ["demo/services/orders.py"]

    async def test_capped(self, demo: DemoRepo) -> None:
        server = make_repo_server(demo.root, max_commits=1)
        out = await ok(server, "recent_commits", {"service": "payments", "since": SINCE})
        assert len(out["items"]) == 1
        assert out["total"] == 2
        assert out["truncated"] is True

    async def test_unknown_service_lists_known_ones(self, demo: DemoRepo) -> None:
        text = await failed(
            make_repo_server(demo.root), "recent_commits", {"service": "billing", "since": SINCE}
        )
        assert "unknown service 'billing'; known services: inventory, orders, payments" in text

    async def test_since_needs_a_timezone(self, demo: DemoRepo) -> None:
        args = {"service": "payments", "since": "2026-12-14T09:00:00"}
        assert "must include a timezone" in await failed(
            make_repo_server(demo.root), "recent_commits", args
        )

    async def test_since_too_old(self, demo: DemoRepo) -> None:
        since = (NOW - timedelta(days=91)).isoformat()
        args = {"service": "payments", "since": since}
        assert "more than 90 days ago" in await failed(
            make_repo_server(demo.root), "recent_commits", args
        )

    async def test_not_a_repository(self, tmp_path: Path) -> None:
        (tmp_path / "demo/services").mkdir(parents=True)
        (tmp_path / "demo/services/payments.py").write_text("x = 1\n")
        args = {"service": "payments", "since": SINCE}
        assert "git log failed" in await failed(make_repo_server(tmp_path), "recent_commits", args)


class TestShowDiff:
    async def test_hunks_are_cited_by_path_commit_and_lines(self, demo: DemoRepo) -> None:
        out = await ok(make_repo_server(demo.root), "show_diff", {"commit": demo.shas["fee"]})
        commit = out["commit"]
        assert commit["sha"] == demo.shas["fee"]
        (hunk,) = out["items"]  # README.md changed too, but it is outside demo/
        assert hunk["path"] == "demo/services/payments.py"
        assert hunk["change"] == "modified"
        assert hunk["citation_id"] == (
            f"code:demo/services/payments.py@{commit['short_sha']}"
            f"#L{hunk['new_start']}-L{hunk['new_start'] + hunk['new_lines'] - 1}"
        )
        assert "-    if not 0 <= percent <= 10:" in hunk["text"]
        assert "+    if not 0 <= percent <= 1:  # a fraction now" in hunk["text"]
        assert out["total"] == 1
        assert out["truncated"] is False

    async def test_short_sha_resolves_to_the_full_one(self, demo: DemoRepo) -> None:
        out = await ok(make_repo_server(demo.root), "show_diff", {"commit": demo.shas["fee"][:8]})
        assert out["commit"]["sha"] == demo.shas["fee"]

    async def test_added_files_and_many_hunks(self, demo: DemoRepo) -> None:
        out = await ok(make_repo_server(demo.root), "show_diff", {"commit": demo.shas["orders"]})
        changes = {h["path"]: h["change"] for h in out["items"]}
        assert changes == {
            "demo/services/inventory.py": "added",
            "demo/services/orders.py": "modified",
        }

    async def test_hunks_and_lines_are_capped(self, demo: DemoRepo) -> None:
        server = make_repo_server(demo.root, max_hunks=1, max_hunk_lines=5)
        out = await ok(server, "show_diff", {"commit": demo.shas["initial"]})
        assert len(out["items"]) == 1
        assert out["total"] == 3  # the empty __init__.py has no hunk
        assert out["truncated"] is True
        assert len(out["items"][0]["text"].splitlines()) <= 5

    async def test_long_lines_are_clipped(self, demo: DemoRepo) -> None:
        server = make_repo_server(demo.root, max_line_chars=20)
        out = await ok(server, "show_diff", {"commit": demo.shas["fee"]})
        assert all(len(line) <= 20 for line in out["items"][0]["text"].splitlines())
        assert out["truncated"] is True

    @pytest.mark.parametrize("commit", ["abc", "HEAD", "ABCDEF1", "-p", "a" * 41])
    async def test_malformed_commits_are_refused(self, demo: DemoRepo, commit: str) -> None:
        text = await failed(make_repo_server(demo.root), "show_diff", {"commit": commit})
        assert "7 to 40 lowercase hex characters" in text

    async def test_unknown_commit(self, demo: DemoRepo) -> None:
        text = await failed(make_repo_server(demo.root), "show_diff", {"commit": "0" * 40})
        assert f"no commit {'0' * 40} in this repository" in text


class TestSearchCode:
    async def test_match_with_numbered_context(self, demo: DemoRepo) -> None:
        out = await ok(make_repo_server(demo.root), "search_code", {"query": "FEE_PERCENT MUST"})
        (match,) = out["items"]
        assert match["citation_id"] == "code:demo/services/payments.py#L5-L9"
        assert match["match_lines"] == [7]
        assert match["text"].splitlines()[2] == (
            '7:         msg = f"fee_percent must be between 0 and 10, got {fee_percent}"'
        )
        assert match["summary"].startswith("demo/services/payments.py:7: msg = ")

    async def test_nearby_matches_merge(self, demo: DemoRepo) -> None:
        out = await ok(make_repo_server(demo.root), "search_code", {"query": "percent"})
        (match,) = out["items"]
        assert match["match_lines"] == [4, 5, 6, 7, 9]
        assert (match["start_line"], match["end_line"]) == (2, 9)

    async def test_glob_limits_files(self, demo: DemoRepo) -> None:
        server = make_repo_server(demo.root)
        everywhere = await ok(server, "search_code", {"query": '"""'})
        common = await ok(server, "search_code", {"query": '"""', "path_glob": "common/*"})
        assert {m["path"] for m in common["items"]} == {"demo/common/app.py"}
        assert len(everywhere["items"]) == 4

    async def test_capped_and_clipped(self, demo: DemoRepo) -> None:
        server = make_repo_server(demo.root, max_matches=2, max_line_chars=20)
        out = await ok(server, "search_code", {"query": '"""'})
        assert len(out["items"]) == 2
        assert out["total"] == 4
        assert out["truncated"] is True

    async def test_skips_caches_binaries_and_large_files(self, tmp_path: Path) -> None:
        build = build_demo_repo(tmp_path)
        (build.root / "demo/services/__pycache__").mkdir()
        (build.root / "demo/services/__pycache__/x.py").write_text("needle\n")
        (build.root / "demo/services/blob.py").write_bytes(b"needle \xff\xfe\n")
        (build.root / "demo/services/big.py").write_text("needle\n" * 100)
        (build.root / "demo/services/small.py").write_text("needle\n")
        out = await ok(
            make_repo_server(build.root, max_file_bytes=100), "search_code", {"query": "needle"}
        )
        assert [m["path"] for m in out["items"]] == ["demo/services/small.py"]

    @pytest.mark.parametrize("glob", ["/etc/*", "../*", "services/../../*", "a\\b", ""])
    async def test_globs_outside_the_code_are_refused(self, demo: DemoRepo, glob: str) -> None:
        args = {"query": "root", "path_glob": glob}
        assert "relative pattern inside" in await failed(
            make_repo_server(demo.root), "search_code", args
        )


class TestSearchRunbooks:
    async def test_best_section_first(self, demo: DemoRepo) -> None:
        out = await ok(
            make_repo_server(demo.root),
            "search_runbooks",
            {"query": "fee_percent must be between 0 and 10"},
        )
        best = out["items"][0]
        assert best["citation_id"] == "runbook:bad-config#symptoms"
        assert best["category"] == "config"
        assert best["alerts"] == ["HighErrorRate"]
        assert best["summary"] == "A bad configuration value: Symptoms"
        assert "README" not in {i["runbook_id"] for i in out["items"]}

    async def test_alert_names_match(self, demo: DemoRepo) -> None:
        out = await ok(make_repo_server(demo.root), "search_runbooks", {"query": "ServiceDown"})
        assert {i["runbook_id"] for i in out["items"]} == {"service-down"}

    async def test_capped_and_clipped(self, demo: DemoRepo) -> None:
        server = make_repo_server(demo.root, max_runbook_hits=1, max_section_chars=100)
        out = await ok(server, "search_runbooks", {"query": "service value fix"})
        assert len(out["items"]) == 1
        assert out["truncated"] is True

    async def test_nothing_found(self, demo: DemoRepo) -> None:
        out = await ok(make_repo_server(demo.root), "search_runbooks", {"query": "kubernetes"})
        assert out["items"] == []
        assert out["total"] == 0

    async def test_a_broken_runbook_is_an_error(self, tmp_path: Path) -> None:
        build = build_demo_repo(tmp_path)
        (build.root / "runbooks/broken.md").write_text("no title\n")
        text = await failed(make_repo_server(build.root), "search_runbooks", {"query": "fix"})
        assert "runbooks could not be read: broken: the first line must be" in text


class TestShellMetacharactersAreInert:
    """Arguments reach git and the file system as plain data, never through a shell."""

    PAYLOADS = (
        "$(touch {marker})",
        "`touch {marker}`",
        "x; touch {marker}",
        "x && touch {marker}",
        "x | touch {marker}",
        "--output={marker}",
    )

    async def test_no_payload_runs(self, demo: DemoRepo, tmp_path: Path) -> None:
        marker = tmp_path / "pwned"
        server = make_repo_server(demo.root)
        for template in self.PAYLOADS:
            payload = template.format(marker=marker)
            assert (await call(server, "show_diff", {"commit": payload})).is_error
            assert (
                await call(server, "recent_commits", {"service": payload, "since": SINCE})
            ).is_error
            code = await ok(server, "search_code", {"query": payload})
            assert code["items"] == []
            await ok(server, "search_runbooks", {"query": payload})
            glob = await call(server, "search_code", {"query": "x", "path_glob": payload})
            assert glob.is_error or glob.structured_content["items"] == []
        assert not marker.exists()
        assert not (demo.root / "pwned").exists()


async def test_built_from_settings(demo: DemoRepo) -> None:
    from incidentpilot.mcp_servers.repo_runbook import RepoSettings, from_settings

    server = from_settings(RepoSettings(root=demo.root))
    out = await ok(server, "search_runbooks", {"query": "ServiceDown"})
    assert out["items"][0]["runbook_id"] == "service-down"
