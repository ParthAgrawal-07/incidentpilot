"use client";

import { useEffect, useState } from "react";

import { callApi } from "./api";
import { EVENT_KINDS } from "./report";
import type { Report, Run, RunEvent } from "./types";

export type Connection = "connecting" | "live" | "reconnecting" | "ended" | "missing" | "offline";

export interface LiveRun {
  run: Run | null;
  report: Report | null;
  events: RunEvent[];
  connection: Connection;
}

const REFRESH_MS = 300;

/** Follows a run over server-sent events and reloads its report as things happen. */
export function useRun(runId: string): LiveRun {
  const [state, setState] = useState<LiveRun>({
    run: null,
    report: null,
    events: [],
    connection: "connecting",
  });

  useEffect(() => {
    const base = `/v1/runs/${encodeURIComponent(runId)}`;
    const source = new EventSource(`${base}/events`);
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    const patch = (change: Partial<LiveRun>) => {
      if (!stopped) setState((before) => ({ ...before, ...change }));
    };

    async function load() {
      timer = undefined;
      const [run, report] = await Promise.all([
        callApi<Run>(base),
        callApi<Report>(`${base}/report`),
      ]);
      if (run.data && report.data) patch({ run: run.data, report: report.data });
      else if (run.status === 404 || run.status === 422) {
        source.close();
        patch({ connection: "missing" });
      } else patch({ connection: "offline" });
    }
    const refresh = () => {
      timer ??= setTimeout(() => void load(), REFRESH_MS); // events come in bursts
    };

    source.onopen = () => {
      // The server sends every event again after a reconnect without a last id.
      patch({ connection: "live" });
      refresh();
    };
    source.onerror = () => {
      patch({ connection: source.readyState === EventSource.CLOSED ? "offline" : "reconnecting" });
    };
    const seen = new Set<string>();
    for (const kind of EVENT_KINDS) {
      source.addEventListener(kind, (message: MessageEvent<string>) => {
        const id = message.lastEventId || message.data;
        if (stopped || seen.has(id)) return;
        seen.add(id);
        const event = JSON.parse(message.data) as RunEvent;
        setState((before) => ({ ...before, events: [...before.events, event] }));
        refresh();
      });
    }
    source.addEventListener("end", () => {
      source.close();
      patch({ connection: "ended" });
      refresh();
    });
    void load();

    return () => {
      stopped = true;
      clearTimeout(timer);
      source.close();
    };
  }, [runId]);

  return state;
}
