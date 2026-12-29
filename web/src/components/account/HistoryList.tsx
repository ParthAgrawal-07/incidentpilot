"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { LocalTime } from "@/components/common/LocalTime";
import { callApi } from "@/lib/api";
import { runUrl } from "@/lib/demo";
import { keepOlder, olderOf } from "@/lib/olderRuns";
import { toast } from "@/lib/toast";
import type { HistoryEntry } from "@/lib/types";

const REFRESH_MS = 5000;

const isWorking = (run: HistoryEntry) => run.status === "pending" || run.status === "running";
const newestFirst = (a: HistoryEntry, b: HistoryEntry) =>
  Date.parse(b.started_at) - Date.parse(a.started_at);

function stateOf(run: HistoryEntry): string {
  if (isWorking(run)) return "Investigating";
  if (run.status === "succeeded") return `Took ${Math.round(run.seconds)} seconds`;
  if (run.status === "partial") return "Ended early";
  if (run.status === "failed") return "Failed";
  return run.status.replaceAll("_", " ");
}

/** ``more``, with the entries of ``held`` it does not have. The newer states in ``more`` win. */
function joined(more: HistoryEntry[], held: HistoryEntry[]): HistoryEntry[] {
  const known = new Set(more.map((run) => run.run_id));
  return [...more, ...held.filter((run) => !known.has(run.run_id))].sort(newestFirst);
}

interface HistoryListProps {
  /** The first page, which the server renders again while a run is going. */
  runs: HistoryEntry[];
  /** The address of the next page, or null. */
  older?: string | null;
  /** Whose list it is. What they added to it is there again when they come back to the page. */
  owner?: string;
}

export function HistoryList({ runs, older = null, owner = "" }: HistoryListProps) {
  const router = useRouter();
  const list = useRef<HTMLUListElement>(null);
  /** Everything shown so far that the server's first page may no longer have. */
  const [seen, setSeen] = useState<HistoryEntry[]>(() => olderOf(owner).seen);
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  /** Where the next page is, once this list has loaded one itself. */
  const [next, setNext] = useState<string | null | undefined>(() => olderOf(owner).next);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const working = runs.some(isWorking);
  const address = next === undefined ? older : next;
  const all = joined(runs, seen).filter((run) => !removed.has(run.run_id));

  useEffect(() => {
    keepOlder(owner, { seen: seen.filter((run) => !removed.has(run.run_id)), next });
  }, [owner, seen, removed, next]);

  async function showOlder() {
    if (address === null || loading) return;
    setLoading(true);
    const answer = await callApi<HistoryEntry[]>(address);
    setLoading(false);
    setFailed(!answer.ok);
    const page = answer.data;
    if (!answer.ok || page === null) return;
    setSeen((held) => joined(joined(runs, held), page));
    setNext(answer.next);
  }

  function mark(id: string, gone: boolean) {
    setRemoved((held) => {
      const changed = new Set(held);
      if (gone) changed.add(id);
      else changed.delete(id);
      return changed;
    });
  }

  /** Shows the change at once, and takes it back if the server did not take it. */
  async function remove(run: HistoryEntry) {
    setSeen((held) => joined(held, [run])); // for Undo, after the server has dropped it
    mark(run.run_id, true);
    list.current?.focus(); // the pressed button is gone
    const answer = await callApi("/v1/account/runs/remove", { run_id: run.run_id });
    if (!answer.ok) {
      mark(run.run_id, false);
      toast(`“${run.title}” could not be removed. Try again.`, { bad: true });
      return;
    }
    router.refresh(); // or the page kept for the Back button would still list it
    toast(`Removed “${run.title}” from your history.`, {
      action: { label: "Undo", run: () => void restore(run) },
    });
  }

  async function restore(run: HistoryEntry) {
    mark(run.run_id, false);
    const answer = await callApi("/v1/account/runs/restore", { run_id: run.run_id });
    if (answer.ok) {
      router.refresh();
      return;
    }
    mark(run.run_id, true);
    toast(`“${run.title}” could not be put back.`, {
      bad: true,
      action: { label: "Try again", run: () => void restore(run) },
    });
  }

  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => router.refresh(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [working, router]);

  return (
    <>
      <ul ref={list} className="runs" tabIndex={-1} aria-label="Investigations">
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
            <button
              type="button"
              className="link"
              aria-label={`Remove ${run.title} from your history`}
              onClick={() => void remove(run)}
            >
              Remove
            </button>
          </li>
        ))}
      </ul>
      {all.length === 0 && <p className="lead">You removed everything on this page.</p>}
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
