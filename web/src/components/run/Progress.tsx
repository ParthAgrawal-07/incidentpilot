"use client";

import { useState } from "react";

import { LocalTime } from "@/components/common/LocalTime";
import { describeEvent, levels, meters } from "@/lib/report";
import type { Run, RunEvent } from "@/lib/types";

interface ProgressProps {
  run: Run;
  events: RunEvent[];
  /** The Markdown report of a recording; a live run's is loaded when it is opened. */
  markdown?: string;
}

export function Progress({ run, events, markdown }: ProgressProps) {
  const [text, setText] = useState(markdown ?? "");

  async function load(open: boolean) {
    if (!open || markdown !== undefined) return;
    try {
      const response = await fetch(`/v1/runs/${encodeURIComponent(run.id)}/report.md`);
      setText(response.ok ? await response.text() : "The report could not load.");
    } catch {
      setText("The report could not load.");
    }
  }

  return (
    <section id="progress" aria-labelledby="run-title">
      <h2 id="run-title">Run</h2>
      <dl>
        <dt>Status</dt>
        <dd>
          <span className={`badge ${run.status}`}>{run.status.replaceAll("_", " ")}</span> {run.reason}
        </dd>
        <dt>Trace</dt>
        <dd>{run.trace_id}</dd>
      </dl>
      <div className="budget">
        {meters(run).map(({ label, text: shown, fraction }) => (
          <div key={label} className="meter-row">
            <span className="meter-label">{label}</span>
            {fraction !== null && (
              <meter min={0} max={1} high={0.8} optimum={0} value={fraction} aria-label={`${label} used`} />
            )}
            <span className="meter-text">{shown}</span>
          </div>
        ))}
      </div>
      <h3>Plan</h3>
      <div className="dag">
        {levels(run.steps).map((column) => (
          <div key={column[0]?.id} className="level">
            {column.map((step) => (
              <div key={step.id} className={`step ${step.status}`}>
                <div className="name">{step.id}</div>
                <div className="meta">
                  {[step.service, step.status, (step.attempts ?? 0) > 1 && `${step.attempts} attempts`]
                    .filter(Boolean)
                    .join(", ")}
                </div>
                {step.error && (
                  <div className={step.status === "cancelled" ? "after" : "error"}>{step.error}</div>
                )}
              </div>
            ))}
          </div>
        ))}
      </div>
      <details onToggle={(event) => void load(event.currentTarget.open)}>
        <summary>Full report (Markdown)</summary>
        <pre>{text}</pre>
      </details>
      {events.length > 0 && (
        <>
          <h3>Run events</h3>
          <ol className="timeline" reversed>
            {events.toReversed().map((event, i) => (
              <li key={events.length - i}>
                <LocalTime at={event.at} />
                {describeEvent(event)}
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  );
}
