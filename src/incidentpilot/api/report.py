"""The report of a run: what it found, ranked, with every step's summary."""

from __future__ import annotations

from pydantic import ValidationError

from incidentpilot.api.schemas import Report, StepSummary
from incidentpilot.domain.models import Alert
from incidentpilot.domain.review import (
    CRITIC_ACTION,
    EvidenceQuality,
    RootCauseReport,
    evidence_quality,
)
from incidentpilot.domain.run import Run, StepStatus


def reviewed_report(run: Run) -> RootCauseReport | None:
    """The critic's final report, if its last round has run."""
    for step_id in reversed(run.graph.topological_order()):
        state = run.steps[step_id]
        if run.graph.step(step_id).action != CRITIC_ACTION:
            continue
        if state.status is not StepStatus.SUCCEEDED or "report" not in state.output:
            continue
        try:
            return RootCauseReport.model_validate(state.output["report"])
        except ValidationError:
            return None
    return None


def build_report(run: Run) -> Report:
    verified = reviewed_report(run)
    if verified is not None:
        findings = list(verified.findings)
    else:
        findings = sorted(run.findings(), key=lambda f: f.confidence, reverse=True)
    prompts = list(run.prompts)
    steps: list[StepSummary] = []
    alert: Alert | None = None
    cited = valid = 0
    for step_id, state in run.steps.items():
        total = state.output.get("citations")
        known = state.output.get("valid_citations")
        if isinstance(total, int) and isinstance(known, int):
            cited += total
            valid += known
        step = run.graph.step(step_id)
        if alert is None and "alert" in step.inputs:
            alert = Alert.model_validate(step.inputs["alert"])
        prompt = state.output.get("prompt")
        if isinstance(prompt, str) and prompt not in prompts:
            prompts.append(prompt)
        service = step.inputs.get("service")
        summary = state.output.get("summary")
        dropped = state.output.get("dropped_claims")
        steps.append(
            StepSummary(
                id=step_id,
                action=step.action,
                service=service if isinstance(service, str) else None,
                status=state.status,
                summary=summary if isinstance(summary, str) else None,
                error=state.error,
                dropped_claims=dropped if isinstance(dropped, int) else 0,
            )
        )
    return Report(
        run_id=run.id,
        trace_id=run.trace_id,
        status=run.status,
        complete=run.is_terminal,
        reason=run.reason,
        alert=alert,
        root_cause=findings[0] if findings and (verified is None or verified.verified) else None,
        findings=findings,
        reviewed=verified is not None,
        verified=verified,
        steps=steps,
        usage=run.usage,
        prompts=prompts,
        configuration_guidance=verified.configuration_guidance if verified else None,
        citation_validity=EvidenceQuality(cited=cited, supported=valid),
        evidence_quality=evidence_quality(run.findings(), run.evidence_store(), verified),
    )


def report_markdown(report: Report) -> str:
    """The report as Markdown: the critic's report once reviewed, else a status note."""
    header = f"Run {report.run_id}: {report.status.value} (trace {report.trace_id})"
    if report.verified is not None:
        return f"<!-- {header} -->\n" + report.verified.to_markdown()
    lines = [
        "# Root cause report",
        "",
        f"{header}. The critic has not reviewed these findings yet.",
        "",
    ]
    lines += [f"- {f.claim} (confidence {f.confidence:.2f})" for f in report.findings]
    return "\n".join(lines) + "\n"
