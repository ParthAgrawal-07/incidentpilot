"use client";

import { Investigation } from "@/components/run/Investigation";
import { useRun, type Connection } from "@/lib/useRun";

const SAYS: Record<Connection, string> = {
  connecting: "Connecting.",
  live: "Live",
  reconnecting: "Reconnecting.",
  ended: "Finished",
  missing: "There is no investigation with this id. Check the link.",
  offline: "The server did not answer. Reload the page to try again.",
};

const ENDED = new Set(["succeeded", "partial", "failed"]);

export function LiveRun({ runId, answer }: { runId: string; answer?: string }) {
  const { run, report, events, connection } = useRun(runId);
  if (!run || !report) {
    return (
      <main className="run">
        <section>
          <p role="status">{SAYS[connection]}</p>
        </section>
      </main>
    );
  }
  const ended = ENDED.has(run.status);
  return (
    <Investigation
      run={run}
      report={report}
      events={events}
      state={ended ? "Finished" : SAYS[connection]}
      answer={ended ? answer : undefined}
    />
  );
}
