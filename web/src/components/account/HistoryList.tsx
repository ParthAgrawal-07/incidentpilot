"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { LocalTime } from "@/components/common/LocalTime";
import { callApi } from "@/lib/api";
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

interface HistoryListProps {
  /** The first page, which the server renders again while a run is going. */
  runs: HistoryEntry[];
  /** The address of the next page, or null. */
  older?: string | null;
}

export function HistoryList({ runs, older = null }: HistoryListProps) {
  const router = useRouter();
  const [seen, setSeen] = useState<HistoryEntry[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const working = runs.some(isWorking);
  const address = seen.length === 0 ? older : next;

  // Newer states win, and a run that a new one pushed off the first page stays in the list.
  const fresh = new Set(runs.map((run) => run.run_id));
  const all = [...runs, ...seen.filter((run) => !fresh.has(run.run_id))];

  async function showOlder() {
    if (address === null || loading) return;
    setLoading(true);
    const answer = await callApi<HistoryEntry[]>(address);
    setLoading(false);
    setFailed(!answer.ok);
    if (!answer.ok || answer.data === null) return;
    const known = new Set(all.map((run) => run.run_id));
    setSeen([...all, ...answer.data.filter((run) => !known.has(run.run_id))]);
    setNext(answer.next);
  }

  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => router.refresh(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [working, router]);

  return (
    <>
      <ul className="runs">
        {all.map((run) => (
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
      {address !== null && (
        <p className="more">
          <button type="button" className="plain" onClick={showOlder} aria-busy={loading}>
            {loading ? "Loading…" : "Show older"}
          </button>
          {failed && <span role="status">Older investigations could not load. Try again.</span>}
        </p>
      )}
    </>
  );
}
