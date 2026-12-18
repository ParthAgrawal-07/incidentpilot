"""FixAgent: proposes a patch for a code-caused incident and tests it in a sandbox (IP-16).

The fix step runs after the critic's final round, and only when the verified root cause is a
code change (``is_fixable``). It reads the service's code (CodebasePort), asks the model for a
unified diff, applies it to a snapshot in memory (``apply_patch``, pure), and runs the demo
service's tests over the patched snapshot in a throwaway sandbox (SandboxPort, ADR-0017).

A fix whose tests pass sets ``needs_approval``: the run then waits for a person, and only the
API's approve route can turn the fix into a branch or pull request. Nothing here can approve,
merge or reach GitHub. A fix the model could not write, or whose tests fail, is reported as
such; the diagnosis stands either way.
"""

from __future__ import annotations

import json
import logging
from typing import ClassVar

from pydantic import JsonValue, ValidationError

from incidentpilot.agents.base import AgentDeps
from incidentpilot.agents.quoting import quote_untrusted
from incidentpilot.domain.fix import (
    FIX_ACTION,
    FixDraft,
    FixProposal,
    PatchError,
    SandboxJob,
    SandboxLimits,
    SandboxResult,
    Workspace,
    apply_patch,
    is_fixable,
)
from incidentpilot.domain.llm import LLMRequest, LLMTask, Message
from incidentpilot.domain.ports.codebase import CodebasePort
from incidentpilot.domain.ports.sandbox import SandboxPort
from incidentpilot.domain.review import RootCauseReport
from incidentpilot.domain.run import StepResult
from incidentpilot.orchestrator.context import NonRetryableStepError, StepContext
from incidentpilot.orchestrator.llm import BudgetedLLMClient
from incidentpilot.orchestrator.tracing import agent_span

logger = logging.getLogger(__name__)

PROMPT_NAME = "fix"
MAX_SHOWN_CHARS = 60_000
"""Most characters of code shown to the model in one request."""


class FixAgent:
    """The step handler for ``fix`` steps."""

    action: ClassVar[str] = FIX_ACTION

    def __init__(
        self,
        deps: AgentDeps,
        codebase: CodebasePort,
        sandbox: SandboxPort,
        *,
        limits: SandboxLimits | None = None,
        repairs: int = 1,
    ) -> None:
        if repairs < 0:
            msg = "repairs must be 0 or more"
            raise ValueError(msg)
        self.deps = deps
        self.codebase = codebase
        self.sandbox = sandbox
        self.limits = limits or SandboxLimits()
        self.repairs = repairs

    async def __call__(self, ctx: StepContext) -> StepResult:
        with agent_span("fix") as span:
            span.set_attribute("incidentpilot.prompt", self._prompt_ref())
            result = await self._propose(ctx)
            span.set_attribute("incidentpilot.fix.status", str(result.output.get("status", "")))
            return result

    async def _propose(self, ctx: StepContext) -> StepResult:
        report = _report(ctx)
        if not is_fixable(report.category) or report.service is None:
            return _no_fix(self._prompt_ref(), "the root cause is not a code change")
        workspace = await self.codebase.workspace(report.service)
        if workspace is None:
            return _no_fix(self._prompt_ref(), f"no code found for service {report.service!r}")
        drafted = await self._draft(ctx, report, workspace)
        if isinstance(drafted, str):
            return _no_fix(self._prompt_ref(), drafted, status="no_patch")
        proposal, patched = drafted
        job = SandboxJob(files=patched, command=workspace.test_command, limits=self.limits)
        result = await self.sandbox.run(job)
        logger.info(
            "step %s: fix for %s %s in the sandbox",
            ctx.step.id,
            proposal.service,
            "passed" if result.passed else "failed",
        )
        output: dict[str, JsonValue] = {
            "summary": _summary(proposal, result),
            "prompt": self._prompt_ref(),
            "status": "tested" if result.passed else "tests_failed",
            "tested_digest": workspace.digest(proposal.diff),
            "proposal": proposal.model_dump(mode="json"),
            "sandbox": result.model_dump(mode="json"),
        }
        return StepResult(output=output, needs_approval=result.passed)

    async def _draft(
        self, ctx: StepContext, report: RootCauseReport, workspace: Workspace
    ) -> tuple[FixProposal, dict[str, str]] | str:
        """A proposal and the patched snapshot, or why no valid patch came back."""
        prompt = self.deps.prompts.get(PROMPT_NAME, self.deps.prompt_versions.get(PROMPT_NAME))
        messages = [
            Message(role="system", content=prompt.render()),
            Message(role="user", content=_describe(report, workspace)),
        ]
        problem = "the model gave no diff"
        for _ in range(self.repairs + 1):
            request = LLMRequest(
                task=LLMTask.FIX,
                messages=tuple(messages),
                schema=FixDraft,
                temperature=0.0,
                prompt=prompt.ref,
            )
            response = await BudgetedLLMClient(self.deps.llm, ctx.budget).complete(request)
            draft: FixDraft = response.value
            try:
                patched, changed = apply_patch(workspace.files, draft.diff, workspace.editable)
            except PatchError as exc:
                problem = f"the diff could not be applied: {exc}"
                logger.info("step %s: %s", ctx.step.id, problem)
                messages += [
                    Message(role="assistant", content=draft.model_dump_json()),
                    Message(role="user", content=f"That attempt failed: {exc}. Try again."),
                ]
                continue
            proposal = FixProposal(
                service=workspace.service,
                diff=draft.diff,
                rationale=draft.rationale.strip(),
                files=changed,
            )
            return proposal, patched
        return problem

    def _prompt_ref(self) -> str:
        return self.deps.prompts.get(PROMPT_NAME, self.deps.prompt_versions.get(PROMPT_NAME)).ref


def _report(ctx: StepContext) -> RootCauseReport:
    report_of = ctx.step.inputs.get("report_of")
    output = ctx.upstream.get(report_of) if isinstance(report_of, str) else None
    try:
        return RootCauseReport.model_validate(output.get("report") if output else None)
    except ValidationError as exc:
        msg = f"step {ctx.step.id!r} has no root-cause report to fix"
        raise NonRetryableStepError(msg) from exc


def _describe(report: RootCauseReport, workspace: Workspace) -> str:
    shown: dict[str, str] = {}
    used = 0
    for path in workspace.shown:
        text = workspace.files.get(path)
        if text is None or used + len(text) > MAX_SHOWN_CHARS:
            continue
        shown[path] = text
        used += len(text)
    return quote_untrusted(
        json.dumps(
            {
                "root_cause": report.root_cause,
                "service": report.service,
                "confidence": report.confidence,
                "evidence": [
                    {"source": e.source, "query": e.query, "summary": e.summary}
                    for e in report.evidence
                ],
                "editable": list(workspace.editable),
                "files": shown,
            }
        )
    )


def _no_fix(prompt: str, why: str, *, status: str = "not_applicable") -> StepResult:
    return StepResult(
        output={"summary": f"No fix proposed: {why}.", "prompt": prompt, "status": status}
    )


def _summary(proposal: FixProposal, result: SandboxResult) -> str:
    files = ", ".join(proposal.files)
    if result.passed:
        return f"Proposed a fix to {files}; the tests passed in the sandbox. It waits for approval."
    if result.timed_out:
        why = "the tests timed out"
    elif result.out_of_memory:
        why = "the tests ran out of memory"
    else:
        why = f"the tests failed (exit code {result.exit_code})"
    return f"Proposed a fix to {files}, but {why} in the sandbox, so it is not offered."
