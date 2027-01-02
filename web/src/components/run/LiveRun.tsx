"use client";

import { useEffect, useRef } from "react";

import { Skeleton } from "@/components/common/Skeleton";
import { Investigation } from "@/components/run/Investigation";
import { toast } from "@/lib/toast";
import { useRun, type Connection } from "@/lib/useRun";

const SAYS: Record<Connection, string> = {
  connecting: "Connecting to the investigation…",
  live: "Live",
  reconnecting: "Reconnecting to live updates…",
  ended: "Finished",
  missing: "There is no investigation with this id. Check the link.",
  offline: "The server did not answer. Retrying automatically…",
};

export function LiveRun({ runId, answer }: { runId: string; answer?: string }) {
  const { run, report, events, connection } = useRun(runId);
  const status = run?.status;
  const watched = useRef(false);

  // Someone who watched it work may have scrolled away from the summary by the time it ends.
  useEffect(() => {
    if (status === "pending" || status === "running") watched.current = true;
    if (connection !== "ended" || !watched.current) return;
    watched.current = false;
    if (status === "succeeded") toast("The investigation is finished. The report is ready.");
    else toast("The investigation ended early. The report shows what it found.", { bad: true });
  }, [connection, status]);

  if ((!run || !report) && (connection === "connecting" || connection === "live" || connection === "reconnecting")) {
    return (
      <main id="main" className="run" aria-busy="true">
        <header className="incident-header">
          <div className="run-meta">
            <span>Investigation</span>
            <span className="live-state" role="status">{SAYS[connection]}</span>
          </div>
          <Skeleton className="title" />
          <Skeleton />
        </header>
        <section><Skeleton lines={5} /></section>
        <section><Skeleton lines={4} /></section>
      </main>
    );
  }
  if (!run || !report) {
    return (
      <main id="main" className="run">
        <section>
          <h1>Investigation</h1>
          <p role="status">{SAYS[connection]}</p>
          {(connection === "offline" || connection === "missing") && (
            <div className="actions">
              {connection === "offline" && <button onClick={() => window.location.reload()}>Retry now</button>}
              <a href="/#examples">Open a recorded investigation</a>
            </div>
          )}
        </section>
      </main>
    );
  }
  const says = connection === "offline" ? "Showing the last report. Retrying…" : SAYS[connection];
  const state = run.private ? `${says}. Only you can open this.` : says;
  return (
    <Investigation
      run={run}
      report={report}
      events={events}
      state={state}
      answer={report.complete ? answer : undefined}
    />
  );
}
