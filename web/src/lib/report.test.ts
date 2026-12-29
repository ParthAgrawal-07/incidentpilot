import { describe, expect, it } from "vitest";

import { recording } from "./examples";
import { alternatives, evidenceIndex, headline, levels, meters, readable, story } from "./report";
import type { Report, RunStep } from "./types";

const EMPTY: Report = { complete: false, reviewed: false, root_cause: null, findings: [] };
const saved = recording("orders-time-out");
if (!saved) throw new Error("the recording is missing");
const { report, run } = saved;

describe("the report", () => {
  it("leads with the verified cause and links its evidence", () => {
    const view = headline(report);
    expect(view.state).toBe("verified");
    expect(view.claim).toBe(report.root_cause?.claim);
    const index = evidenceIndex(report);
    expect(view.cites.every((key) => index.has(key))).toBe(true);
  });

  it("says when it is still looking and when it found nothing", () => {
    expect(headline(EMPTY).state).toBe("pending");
    expect(headline({ ...EMPTY, complete: true }).label).toBe("No root cause named");
  });

  it("lists each observation once, in time order, with anchors in that order", () => {
    const items = [...evidenceIndex(report).values()];
    expect(new Set(items.map((i) => i.key)).size).toBe(items.length);
    const times = items.map((i) => Date.parse(i.observed_at));
    expect(times).toEqual(times.toSorted((a, b) => a - b));
    expect(items.map((i) => i.anchor)).toEqual(items.map((_, n) => `ev-${n + 1}`));
  });

  it("keeps the cause out of the alternatives and marks the alert in the story", () => {
    expect(alternatives(report).map((a) => a.claim)).not.toContain(report.root_cause?.claim);
    const marks = story(report, evidenceIndex(report)).map((entry) => entry.mark);
    expect(marks).toContain("Alert fired");
    expect(marks).toContain("First symptom");
  });

  it("shows what was spent against the budget", () => {
    expect(meters(run).map((m) => m.label)).toEqual(["Tokens", "Cost", "Time"]);
    const priced = { ...run, usage: { tokens: 24251, cost_usd: "0.0065", wall_s: 42 } };
    expect(meters(priced).map((m) => m.text.split(" of ")[0])).toEqual(["24,251", "$0.0065", "42 s"]);
    expect(meters(priced, "de").map((m) => m.text.split(" of ")[0]?.replace(/\s/g, " "))).toEqual([
      "24.251", "0,0065 $", "42 s",
    ]);
    expect(meters(run).every((m) => m.fraction !== null && m.fraction <= 1)).toBe(true);
  });
});

describe("the plan", () => {
  const step = (id: string, depends_on: string[] = []): RunStep => ({
    id,
    action: "a",
    status: "pending",
    depends_on,
  });

  it("puts each step after what it waits for", () => {
    const columns = levels([step("c", ["a", "b"]), step("a"), step("b", ["a"])]);
    expect(columns.map((column) => column.map((s) => s.id))).toEqual([["a"], ["b"], ["c"]]);
  });

  it("survives a plan that waits for itself", () => {
    expect(levels([step("a", ["b"]), step("b", ["a"])]).flat()).toHaveLength(2);
  });

  it("puts the planning step before the steps it planned", () => {
    const columns = levels([step("plan"), step("logs"), step("critic", ["logs"])]);
    expect(columns.map((column) => column.map(({ id }) => id))).toEqual([["plan"], ["logs"], ["critic"]]);
  });
});

describe("log lines and metrics in words", () => {
  it("reads a JSON log line", () => {
    const line = 'orders: {"service": "orders", "message": "call failed", "detail": "timed out"}';
    expect(readable("loki", line)).toBe("orders: call failed (timed out)");
  });

  it("reads a line that lost its middle, and names the error at its end", () => {
    const cut = 'payments: {"service": "payments", "message": "unhandled error", "error": "Trace…got -5"}';
    expect(readable("loki", cut)).toContain("unhandled error (Trace…got -5)");
    expect(readable("loki", 'x: {"message": "unhandled error", "rou…')).toBe("unhandled error");
  });

  it("reads a metric, and leaves anything else alone", () => {
    const text = "{}: last 0.72, min 0, max 1, mean 0.725 over 59 points";
    expect(readable("prometheus", text)).toBe("0.72 at the end, between 0 and 1, 0.725 on average");
    expect(readable("loki", "plain text")).toBe("plain text");
    expect(readable("git", "abc fix: x")).toBe("abc fix: x");
  });
});

it("does not tell users to wait for review after a run ended", () => {
  expect(headline({ ...report, reviewed: false }).label).toBe("Unreviewed finding");
});

it("does not mark an unrelated service's earlier log as the incident symptom", () => {
  const index = evidenceIndex(report);
  const first = story(report, index).find((entry) => entry.mark === "First symptom");
  expect(first?.key).toBeDefined();
  expect(index.get(first?.key ?? "")?.query).toContain("orders");
});

it("keeps separate findings with identical text and different services", () => {
  const root = { claim: "Slow query", service: "orders" };
  const other = { ...root, service: "inventory" };
  const findings = [root, other];
  const ranking = [root, other].map((f, i) => ({ ...f, score: 8 - i, signals: [f.service] }));
  const result = alternatives({ ...report, root_cause: root, findings, verified: { findings, ranking } });
  expect(result).toHaveLength(1);
  expect(result[0]?.signals).toEqual(["inventory"]);
});

it("shows the calibrated confidence and certainty once the report is reviewed", () => {
  const verified = { ...report.verified, confidence: 0.82, certainty: "high" as const, model_confidence: 0.95 };
  const view = headline({ ...report, verified });
  expect(view.confidence).toBe(0.82);
  expect(view.confidenceLabel).toBe("Confidence");
  expect(view.label).toBe("Likely cause · high certainty");
  expect(headline({ ...report, verified: { ...verified, certainty: null } }).confidenceLabel).toBe(
    "Model confidence",
  );
});

it("says why no cause is named", () => {
  const verified = { insufficient_reasons: ["payments has no metrics or logs"] };
  const view = headline({ ...EMPTY, complete: true, reviewed: true, verified });
  expect(view.state).toBe("none");
  expect(view.missing).toEqual(["payments has no metrics or logs"]);
});
