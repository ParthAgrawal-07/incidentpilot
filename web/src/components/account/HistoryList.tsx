"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { LocalTime } from "@/components/common/LocalTime";
import { runUrl } from "@/lib/demo";
import type { HistoryEntry } from "@/lib/types";

const REFRESH_MS = 5000;

const isWorking = (run: HistoryEntry) => run.status === "pending" || run.status === "running";

function stateOf(run: HistoryEntry): string {
  if (isWorking(run)) return "Investigating";
  if (run.status === "succeeded") return `Took ${Math.round(run.seconds)} seconds`;
  if (run.status === "partial") return "Ended early";
  if (run.status === "failed") return "Failed";
  return run.status.replaceAll("_", " ");
}

export function HistoryList({ runs }: { runs: HistoryEntry[] }) {
  const router = useRouter();
  const working = runs.some(isWorking);

  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => router.refresh(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [working, router]);

  return (
    <ul className="runs">
      {runs.map((run) => (
        <li key={run.run_id}>
          <Link href={runUrl(run.run_id, run.preset)}>
            <span>
              <b>{run.title}</b>
              <br />
              <span className="when">
                <LocalTime at={run.started_at} show="both" />
              </span>
            </span>
            <span className="found">
              {run.finding ??
                (isWorking(run) ? "Looking for the cause." : "It did not name a root cause.")}
            </span>
            <span className="state">{stateOf(run)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}
