"""The report of a run: what it found, ranked, with every step's summary."""

from __future__ import annotations

from incidentpilot.api.schemas import Report, StepSummary
from incidentpilot.domain.models import Alert
from incidentpilot.domain.run import Run


def build_report(run: Run) -> Report:
    findings = sorted(run.findings(), key=lambda f: f.confidence, reverse=True)
    prompts = list(run.prompts)
    steps: list[StepSummary] = []
    alert: Alert | None = None
    for step_id, state in run.steps.items():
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
        status=run.status,
        complete=run.is_terminal,
        reason=run.reason,
        alert=alert,
        root_cause=findings[0] if findings else None,
        findings=findings,
        steps=steps,
        usage=run.usage,
        prompts=prompts,
    )
