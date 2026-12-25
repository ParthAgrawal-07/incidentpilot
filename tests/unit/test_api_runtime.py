"""Local mode end to end, with no network: webhook in, planned run, agents, grounded report."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from incidentpilot.__main__ import main
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.bootstrap import create_api, default_budget
from incidentpilot.config import Settings
from incidentpilot.domain.llm import LLMRequest, LLMTask
from incidentpilot.domain.tools import ToolItem, ToolResult
from tests.support.tools import FakeTools

SECRET = "runtime-test-secret-0123456789"  # noqa: S105 - test-only value
STARTS = datetime.now(UTC) - timedelta(minutes=5)


def answer(request: LLMRequest[Any]) -> dict[str, Any]:
    if request.task is LLMTask.PLAN:
        return {
            "rationale": "Check the payments logs.",
            "steps": [{"id": "logs-payments", "kind": "logs", "service": "payments"}],
        }
    if request.task is LLMTask.CRITIQUE:
        return {
            "verdicts": [
                {
                    "claim_id": 0,
                    "role": "cause",
                    "verdict": "supported",
                    "reason": "The log line shows the validation error.",
                    "citations": ["log:1"],
                }
            ]
        }
    return {
        "summary": "Payments rejects charges: fee_fraction must be below 1.",
        "claims": [
            {
                "claim": "Charges fail validation of fee_fraction.",
                "citations": ["log:1"],
                "confidence": 0.9,
                "category": "code_change",
            },
            {"claim": "The disk is full.", "citations": ["log:404"]},
        ],
    }


LOGS = ToolResult(
    tool="search_logs",
    source="loki",
    query='{service="payments"}',
    items=(
        ToolItem(
            citation_id="log:1", observed_at=STARTS, summary="ERROR fee_fraction must be below 1"
        ),
    ),
)


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    settings = Settings(webhook_secret=SecretStr(SECRET), _env_file=None)
    api = create_api(
        settings, llm=FakeLLM(responder=answer), tools=FakeTools({"search_logs": LOGS})
    )
    async with api.router.lifespan_context(api):
        yield api
    assert api.state.service is None


async def test_an_alert_becomes_a_finished_run_with_a_grounded_report(app: FastAPI) -> None:
    body = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "HighErrorRate",
                    "service": "payments",
                    "severity": "critical",
                },
                "startsAt": STARTS.isoformat(),
                "fingerprint": "fp1",
            }
        ],
    }
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        hook = await client.post(
            "/v1/webhooks/alertmanager",
            content=json.dumps(body),
            headers={"Authorization": f"Bearer {SECRET}", "content-type": "application/json"},
        )
        run_id = hook.json()["alerts"][0]["run_id"]
        report: dict[str, Any] = {}
        for _ in range(200):
            report = (await client.get(f"/v1/runs/{run_id}/report")).json()
            if report["complete"]:
                break
            await asyncio.sleep(0.02)
        markdown = (await client.get(f"/v1/runs/{run_id}/report.md")).text

    assert report["status"] == "succeeded", report
    assert report["root_cause"]["claim"] == "Charges fail validation of fee_fraction."
    assert [e["id"] for e in report["root_cause"]["evidence"]] == ["log:1"]
    assert len(report["findings"]) == 1
    assert report["reviewed"] is True
    assert report["verified"]["category"] == "code_change"
    assert report["verified"]["rejected_claims"] == []
    assert report["steps"][1]["dropped_claims"] == 1
    assert report["evidence_quality"]["reviewed"] is True
    assert report["evidence_quality"]["supported"] == 1
    assert [s["id"] for s in report["steps"]] == ["plan", "logs-payments", "critic"]
    assert report["prompts"] == ["planner/v3", "logs/v2", "critic/v5"]
    assert report["usage"]["tokens"] == 450
    assert report["trace_id"] == UUID(run_id).hex
    assert markdown.startswith(
        f"<!-- Run {run_id}: succeeded (trace {UUID(run_id).hex}) -->\n# Root cause report\n"
    )
    assert "**Root cause:** Charges fail validation of fee_fraction." in markdown
    assert "## Rejected claims\n\nNone.\n" in markdown


def test_the_default_budget_comes_from_settings() -> None:
    settings = Settings(run_max_tokens=10, plan_max_steps=3, _env_file=None)

    budget = default_budget(settings)

    assert budget.max_tokens == 10
    assert budget.max_steps == 10  # planning, the plan, the critic and its follow-ups


def test_the_command_line_starts_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr("uvicorn.run", lambda target, **kw: calls.append((target, kw)))
    logs: list[str] = []
    monkeypatch.setattr("incidentpilot.bootstrap.logs", logs.append)

    assert main(["api", "--port", "9999"]) == 0
    assert calls == [
        (
            "incidentpilot.bootstrap:create_api",
            {
                "factory": True,
                "host": "127.0.0.1",
                "port": 9999,
                "log_config": None,
                "access_log": False,
            },
        )
    ]
    assert logs == ["api"]


def test_the_command_line_needs_a_command() -> None:
    with pytest.raises(SystemExit):
        main([])
