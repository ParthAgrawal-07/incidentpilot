"use client";

import { useMemo, useState, type ReactNode } from "react";

import { Alternatives, EvidenceList, Headline, InShort, Story } from "@/components/run/Findings";
import { Progress } from "@/components/run/Progress";
import { evidenceIndex } from "@/lib/report";
import type { Report, Run, RunEvent } from "@/lib/types";

interface InvestigationProps {
  run: Run;
  report: Report;
  state: ReactNode;
  events?: RunEvent[];
  markdown?: string;
  answer?: string;
}

const notices: Record<string, string> = {
  partial: "Partial results. Some steps did not finish.",
  failed: "Investigation failed.",
  waiting_approval: "Investigation paused for fix approval.",
};

export function Investigation({ run, report, state, events = [], markdown, answer }: InvestigationProps) {
  const index = useMemo(() => evidenceIndex(report), [report]);
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const [search, setSearch] = useState("");
  const working = run.status === "pending" || run.status === "running";
  const alert = report.alert;
  const notice = notices[run.status];

  function toggle(key: string, open: boolean) {
    setOpened((current) => {
      if (current.has(key) === open) return current;
      const next = new Set(current);
      if (open) next.add(key);
      else next.delete(key);
      return next;
    });
  }

  function follow(key: string) {
    const target = index.get(key);
    if (!target) return;
    setSearch("");
    toggle(key, true);
    // The destination may have been filtered out before this click.
    requestAnimationFrame(() => {
      const panel = document.getElementById(target.anchor);
      panel?.scrollIntoView({ block: "start" });
      panel?.querySelector("summary")?.focus({ preventScroll: true });
    });
  }

  const parts = { report, index };
  const progress = <Progress key="progress" run={run} events={events} markdown={markdown} />;
  return (
    <main className="run">
      <header className="incident-header">
        <div className="run-meta">
          <span>Investigation</span>
          <span className="live-state" role="status">{state}</span>
        </div>
        <h1>{alert ? <>{alert.name} <span>on</span> {alert.service}</> : "Incident report"}</h1>
        {alert?.summary && <p>{alert.summary}</p>}
        <nav aria-label="Report sections">
          <a href="#incident">Summary</a>
          {working && <a href="#progress">Run progress</a>}
          <a href="#story">Timeline</a>
          <a href="#evidence">Evidence ({index.size})</a>
          <a href="#alternatives">Other findings</a>
          {!working && <a href="#progress">Run details</a>}
        </nav>
      </header>
      {notice && (
        <aside className="run-notice" role="status">
          <strong>{notice}</strong> {run.reason} <a href="#progress">View steps</a>
        </aside>
      )}
      <section id="incident" aria-label="Investigation summary">
        <InShort report={report} />
        <Headline {...parts} onOpen={follow} />
        {answer && (
          <aside className="answer">
            <h2>What we actually broke</h2>
            <p>{answer}</p>
          </aside>
        )}
      </section>
      {working && progress}
      <Story {...parts} onOpen={follow} />
      <EvidenceList {...parts} opened={opened} onToggle={toggle} search={search} onSearch={setSearch} />
      <Alternatives {...parts} onOpen={follow} />
      {!working && progress}
    </main>
  );
}
