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
  owner?: string | null;
}

/** What one request may name (api/account_routes.py). */
const AT_ONCE = 40;

/** Tells the server about every run, in as many requests as it takes. */
async function tell(what: "remove" | "restore", runs: HistoryEntry[]): Promise<boolean> {
  const ids = runs.map((run) => run.run_id);
  const batches = [];
  for (let i = 0; i < ids.length; i += AT_ONCE) batches.push(ids.slice(i, i + AT_ONCE));
  const answers = await Promise.all(
    batches.map((some) =>
      callApi(
        `/v1/account/runs/${what}`,
        some.length === 1 ? { run_id: some[0] } : { run_ids: some },
      ),
    ),
  );
  return answers.every((answer) => answer.ok);
}

const named = (runs: HistoryEntry[]) =>
  runs.length === 1 ? `“${runs[0]?.title}”` : `${runs.length} investigations`;

export function HistoryList({ runs, older = null, owner: person }: HistoryListProps) {
  const owner = person ?? "";
  const router = useRouter();
  const list = useRef<HTMLUListElement>(null);
  /** Everything shown so far that the server's first page may no longer have. */
  const [seen, setSeen] = useState<HistoryEntry[]>(() => olderOf(owner).seen);
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  /** Where the next page is, once this list has loaded one itself. */
  const [next, setNext] = useState<string | null | undefined>(() => olderOf(owner).next);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  /** The runs ticked for removing together; null while nobody is choosing. */
  const [picked, setPicked] = useState<ReadonlySet<string> | null>(null);
  const working = runs.some(isWorking);
  const address = next === undefined ? older : next;
  const all = joined(runs, seen).filter((run) => !removed.has(run.run_id));
  const chosen = all.filter((run) => picked?.has(run.run_id));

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

  function mark(some: HistoryEntry[], gone: boolean) {
    setRemoved((held) => {
      const changed = new Set(held);
      for (const { run_id } of some) {
        if (gone) changed.add(run_id);
        else changed.delete(run_id);
      }
      return changed;
    });
  }

  function pick(id: string, on: boolean) {
    setPicked((held) => {
      const changed = new Set(held);
      if (on) changed.add(id);
      else changed.delete(id);
      return changed;
    });
  }

  /** Shows the change at once, and takes it back if the server did not take it. */
  async function remove(some: HistoryEntry[]) {
    if (some.length === 0) return;
    setSeen((held) => joined(held, some)); // for Undo, after the server has dropped them
    mark(some, true);
    setPicked(null);
    list.current?.focus(); // the pressed button is gone
    if (!(await tell("remove", some))) {
      mark(some, false);
      if (some.length > AT_ONCE) router.refresh(); // some may be gone
      toast(`${named(some)} could not be removed. Try again.`, { bad: true });
      return;
    }
    router.refresh(); // or the page kept for the Back button would still list them
    toast(`Removed ${named(some)} from your history.`, {
      action: { label: "Undo", run: () => void restore(some) },
    });
  }

  async function restore(some: HistoryEntry[]) {
    mark(some, false);
    if (await tell("restore", some)) {
      router.refresh();
      return;
    }
    mark(some, true);
    toast(`${named(some)} could not be put back.`, {
      bad: true,
      action: { label: "Try again", run: () => void restore(some) },
    });
  }

  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => router.refresh(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [working, router]);

  return (
    <>
      {all.length > 1 && (
        <div className="picking" role="group" aria-label="Remove several">
          {picked === null ? (
            <button type="button" className="link" onClick={() => setPicked(new Set())}>
              Select several
            </button>
          ) : (
            <>
              <button
                type="button"
                className="plain"
                disabled={chosen.length === 0}
                onClick={() => void remove(chosen)}
              >
                {chosen.length > 0 ? `Remove ${chosen.length}` : "Remove"}
              </button>
              <button
                type="button"
                className="link"
                onClick={() => setPicked(new Set(all.map((run) => run.run_id)))}
              >
                Select all {all.length} shown
              </button>
              <button type="button" className="link" onClick={() => setPicked(null)}>
                Cancel
              </button>
            </>
          )}
        </div>
      )}
      <ul ref={list} className={picked ? "runs choosing" : "runs"} tabIndex={-1} aria-label="Investigations">
        {all.map((run) => (
          <li key={run.run_id}>
            {picked && (
              <input
                type="checkbox"
                aria-label={`Select ${run.title}`}
                checked={picked.has(run.run_id)}
                onChange={(event) => pick(run.run_id, event.target.checked)}
              />
            )}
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
            {!picked && (
              <button
                type="button"
                className="link"
                aria-label={`Remove ${run.title} from your history`}
                onClick={() => void remove([run])}
              >
                Remove
              </button>
            )}
          </li>
        ))}
      </ul>
      {all.length === 0 && (
        <p className="lead">
          {removed.size > 0 ? "You removed everything on this page." : "There are none of these."}
        </p>
      )}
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
