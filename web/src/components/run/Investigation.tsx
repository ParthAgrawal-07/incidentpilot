"use client";

import { useMemo, useState, type ReactNode } from "react";

import { Alternatives, EvidenceList, Headline, Story } from "@/components/run/Findings";
import { Progress } from "@/components/run/Progress";
import { alertLine, evidenceIndex } from "@/lib/report";
import type { Report, Run, RunEvent } from "@/lib/types";

interface InvestigationProps {
  run: Run;
  report: Report;
  /** Where the page stands: "Live", "Recorded on …". */
  state: ReactNode;
  events?: RunEvent[];
  markdown?: string;
  /** What we really broke. Pass it only once the run has ended. */
  answer?: string;
}

export function Investigation({ run, report, state, events = [], markdown, answer }: InvestigationProps) {
  const index = useMemo(() => evidenceIndex(report), [report]);
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const working = run.status === "pending" || run.status === "running";

  function toggle(anchor: string, open: boolean) {
    if (opened.has(anchor) === open) return;
    const next = new Set(opened);
    if (open) next.add(anchor);
    else next.delete(anchor);
    setOpened(next);
  }

  function follow(anchor: string) {
    toggle(anchor, true);
    // After the browser has followed the link, which would take the focus away again.
    setTimeout(() => document.querySelector<HTMLElement>(`#${anchor} > summary`)?.focus(), 0);
  }

  const parts = { report, index };
  return (
    <main className={working ? "run working" : "run"}>
      <section id="incident" aria-labelledby="incident-title">
        <h2 id="incident-title">Incident</h2>
        <p className="incident-line">{alertLine(report)}</p>
        <p className="live-state" role="status">
          {state}
        </p>
        <Headline {...parts} onOpen={follow} />
      </section>
      {answer && (
        <section className="answer" aria-labelledby="answer-title">
          <h2 id="answer-title">What we actually broke</h2>
          <p>{answer}</p>
        </section>
      )}
      <Story {...parts} onOpen={follow} />
      <EvidenceList {...parts} opened={opened} onToggle={toggle} />
      <Alternatives {...parts} onOpen={follow} />
      <Progress run={run} events={events} markdown={markdown} />
    </main>
  );
}
