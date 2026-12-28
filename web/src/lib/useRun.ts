"use client";

import { useEffect, useState } from "react";

import { callApi } from "./api";
import { backoff } from "./backoff";
import { EVENT_KINDS } from "./report";
import type { Report, Run, RunEvent } from "./types";

export type Connection = "connecting" | "live" | "reconnecting" | "ended" | "missing" | "offline";

export interface LiveRun {
  run: Run | null;
  report: Report | null;
  events: RunEvent[];
  connection: Connection;
}

const INITIAL: LiveRun = { run: null, report: null, events: [], connection: "connecting" };
const REFRESH_MS = 300;
const RETRY_MS = 4000;
const RETRY_MOST_MS = 60000;
const ENDED = new Set(["succeeded", "partial", "failed"]);

/** Keep a single pair of requests in flight. Events during a load require one trailing read. */
export function useRun(runId: string): LiveRun {
  const [state, setState] = useState<LiveRun>(INITIAL);

  useEffect(() => {
    setState(INITIAL);
    const base = `/v1/runs/${encodeURIComponent(runId)}`;
    const source = new EventSource(`${base}/events`);
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let loading = false;
    let dirty = false;
    let stopped = false;
    let complete = false;
    let failures = 0;
    let stream: Connection = "connecting";

    function patch(change: Partial<LiveRun>) {
      if (!stopped) setState((before) => ({ ...before, ...change }));
    }

    function refresh(delay = REFRESH_MS) {
      if (stopped || complete) return;
      if (loading) {
        dirty = true;
        return;
      }
      if (timer === undefined) timer = setTimeout(load, delay);
    }

    function stop() {
      stopped = true;
      controller.abort();
      clearTimeout(timer);
      source.close();
    }

    async function load() {
      timer = undefined;
      loading = true;
      dirty = false;
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]);
      const [run, report] = await Promise.all([
        callApi<Run>(base, undefined, signal),
        callApi<Report>(`${base}/report`, undefined, signal),
      ]);
      loading = false;
      if (stopped) return;
      if (run.status === 404 || run.status === 422) {
        patch({ ...INITIAL, connection: "missing" });
        stop();
        return;
      }
      if (!run.data || !report.data) {
        failures += 1;
        patch({ connection: "offline" });
        const wait = backoff(failures, RETRY_MS, RETRY_MOST_MS);
        refresh(dirty && failures === 1 ? REFRESH_MS : wait);
        return;
      }
      failures = 0;
      // The two endpoints can straddle the final checkpoint. Never pair a finished
      // run with an older report or show "Finished" solely because the stream ended.
      const ended = ENDED.has(run.data.status);
      if (ended !== report.data.complete) {
        refresh(dirty ? REFRESH_MS : RETRY_MS);
        return;
      }
      complete = ended;
      patch({ run: run.data, report: report.data, connection: ended ? "ended" : stream });
      if (dirty) refresh();
      else if (!ended && stream !== "live") refresh(RETRY_MS);
    }

    source.onopen = () => {
      if (complete) return;
      stream = "live";
      patch({ connection: stream });
      if (!loading) {
        clearTimeout(timer);
        timer = undefined;
        refresh();
      }
    };
    source.onerror = () => {
      if (complete) {
        source.close();
        return;
      }
      stream = "reconnecting";
      patch({ connection: stream });
      refresh(RETRY_MS);
    };
    const seen = new Set<string>();
    for (const kind of EVENT_KINDS) {
      source.addEventListener(kind, (message: MessageEvent<string>) => {
        const id = message.lastEventId || message.data;
        if (stopped || seen.has(id)) return;
        let event: RunEvent;
        try {
          event = JSON.parse(message.data) as RunEvent;
          if (event?.kind !== kind || !Number.isFinite(Date.parse(event.at))) return;
        } catch {
          return;
        }
        seen.add(id);
        setState((before) => ({ ...before, events: [...before.events, event] }));
        refresh();
      });
    }
    source.addEventListener("end", () => {
      source.close();
      stream = "reconnecting";
      clearTimeout(timer);
      timer = undefined;
      refresh(0);
    });
    void load();
    return stop;
  }, [runId]);

  return state;
}
