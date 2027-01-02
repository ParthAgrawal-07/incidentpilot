/** What the run page shows, worked out from the API's JSON. No React and no browser here. */
import type { Evidence, Finding, Report, Run, RunEvent, RunStep } from "./types";

const SOURCES: ReadonlyMap<string, string> = new Map([
  ["loki", "logs"],
  ["prometheus", "metrics"],
  ["git", "code change"],
  ["code", "code"],
  ["runbooks", "runbook"],
  ["alertmanager", "alert"],
  ["your logs", "your logs"],
  ["your metrics", "your metrics"],
  ["your changes", "your changes"],
]);

export const sourceName = (source: string): string => SOURCES.get(source) ?? source;

export interface CitedEvidence extends Evidence {
  key: string;
  anchor: string;
  number: number;
  citedBy: string[];
}

const LOGS = new Set(["loki", "your logs"]);
const METRICS = new Set(["prometheus", "your metrics"]);
const CHANGES = new Set(["git", "your changes"]);

const keyOf = (e: Evidence): string => e.id ?? `${e.source}:${e.query}:${e.summary}`;
const byTime = (a: { at: string }, b: { at: string }) => Date.parse(a.at) - Date.parse(b.at);
const words = (text: string) => text.replaceAll("_", " ");

/** Every observation a finding cites, once, in time order, with the claims that cite it. */
export function evidenceIndex(report: Report): Map<string, CitedEvidence> {
  const found = new Map<string, Evidence & { citedBy: string[] }>();
  for (const finding of [...report.findings, ...(report.verified?.findings ?? [])]) {
    for (const item of finding.evidence ?? []) {
      const entry = found.get(keyOf(item)) ?? { ...item, citedBy: [] };
      if (!entry.citedBy.includes(finding.claim)) entry.citedBy.push(finding.claim);
      found.set(keyOf(item), entry);
    }
  }
  return new Map(
    [...found]
      .sort(([, a], [, b]) => Date.parse(a.observed_at) - Date.parse(b.observed_at))
      .map(([key, item], i) => [key, { ...item, key, anchor: `ev-${i + 1}`, number: i + 1 }]),
  );
}

export interface Headline {
  state: "verified" | "preliminary" | "none" | "pending";
  label: string;
  claim: string;
  meta: string;
  confidence: number | null;
  /** "Confidence" when calibrated from the evidence, "Model confidence" otherwise. */
  confidenceLabel: string;
  why: string[];
  cites: string[];
  /** Why no cause is named, when none is. */
  missing: string[];
}

const CERTAINTY: Record<string, string> = {
  high: "Likely cause · high certainty",
  medium: "Likely cause · check before acting",
  low: "Possible cause · low certainty",
};

export function headline(report: Report): Headline {
  const root = report.root_cause;
  const verified = report.reviewed ? report.verified : null;
  if (root) {
    const calibrated = verified?.confidence ?? null;
    const certainty = verified?.certainty ? CERTAINTY[verified.certainty] : undefined;
    return {
      state: report.reviewed ? "verified" : "preliminary",
      label: report.reviewed
        ? certainty ?? "Likely cause · reviewed"
        : report.complete ? "Unreviewed finding" : "Preliminary · review pending",
      claim: root.claim,
      // The report's category may have been corrected by the telemetry (ADR-0043).
      meta: [root.service, root.category && words(root.category)].filter(Boolean).join(", "),
      confidence: calibrated ?? root.confidence ?? null,
      confidenceLabel: calibrated !== null && verified?.certainty ? "Confidence" : "Model confidence",
      why: report.verified?.ranking?.find((r) => r.claim === root.claim)?.signals ?? [],
      cites: (root.evidence ?? []).map(keyOf),
      missing: [],
    };
  }
  const nothing = {
    meta: "", confidence: null, confidenceLabel: "Model confidence", why: [], cites: [], missing: [],
  };
  if (report.reviewed || report.complete) {
    return {
      ...nothing,
      state: "none",
      label: "No root cause named",
      claim: report.reviewed
        ? "Not enough evidence to name a root cause."
        : "The investigation ended without a review.",
      missing: verified?.insufficient_reasons ?? [],
    };
  }
  return { ...nothing, state: "pending", label: "Investigating", claim: "Looking for the root cause…" };
}

export interface Alternative {
  claim: string;
  meta: string;
  signals: string[];
  cites: string[];
}

/** The other findings, best first. */
export function alternatives(report: Report): Alternative[] {
  const ranking = report.verified?.ranking ?? [];
  const findings: Finding[] = report.reviewed ? (report.verified?.findings ?? []) : report.findings;
  return findings
    .slice(report.root_cause ? 1 : 0)
    .map((f, i) => {
      // Rankings and findings have the same order. Different services can share claim text.
      const ranked = ranking[i + (report.root_cause ? 1 : 0)];
      const score = ranked?.score;
      const meta = [f.role, f.service, f.category && words(f.category)];
      if (score !== undefined) meta.push(`score ${score.toFixed(2)}`);
      return {
        claim: f.claim,
        meta: meta.filter(Boolean).join(", "),
        signals: ranked?.signals ?? [],
        cites: (f.evidence ?? []).map(keyOf),
      };
    });
}

export interface StoryEntry {
  at: string;
  source: string;
  summary: string;
  key: string | null;
  mark: string;
}

/** The observations in time order, with the code change, first symptom and alert marked. */
export function story(report: Report, index: Map<string, CitedEvidence>): StoryEntry[] {
  const timeline = report.verified?.timeline ?? [];
  const entries: StoryEntry[] = timeline.length
    ? timeline.map((t) => ({ ...t, key: t.evidence_id ?? null, mark: "" }))
    : [...index.values()].map((e) => ({
        at: e.observed_at,
        source: e.source,
        summary: e.summary,
        key: e.key,
        mark: "",
      }));
  entries.sort(byTime);
  const change = entries.find((e) => CHANGES.has(e.source));
  if (change) change.mark = "Code change";
  const relevant = new Set(
    (report.verified?.findings ?? report.findings)
      .filter((f) => f.role === "symptom" &&
      (f.service === report.alert?.service || f.service === report.root_cause?.service))
      .flatMap((f) => (f.evidence ?? []).map(keyOf)),
  );
  for (const item of report.root_cause?.evidence ?? []) relevant.add(keyOf(item));
  const symptom = entries.find((e) =>
    (LOGS.has(e.source) || METRICS.has(e.source)) && e.key && relevant.has(e.key)
  );
  if (symptom) symptom.mark = "First symptom";
  const alert = report.alert;
  if (alert?.starts_at) {
    const summary = alertLine(report);
    entries.push({ at: alert.starts_at, source: "alert", summary, key: null, mark: "Alert fired" });
  }
  return entries.sort(byTime);
}

export function alertLine(report: Report): string {
  const alert = report.alert;
  if (!alert) return "";
  return `${alert.name} on ${alert.service}${alert.summary ? `: ${alert.summary}` : ""}`;
}

export interface Meter {
  label: string;
  text: string;
  fraction: number | null;
}

/** ``locale`` decides how the numbers look; the money is in dollars, as Groq bills it. */
export function meters(run: Run, locale: string | undefined = "en"): Meter[] {
  const meter = (
    label: string,
    used: string | number | undefined,
    max: string | number | null | undefined,
    show: (n: number) => string,
  ): Meter => {
    const [spent, limit] = [Number(used ?? 0), max == null ? null : Number(max)];
    return {
      label,
      text: limit === null ? show(spent) : `${show(spent)} of ${show(limit)}`,
      fraction: limit ? Math.min(spent / limit, 1) : null,
    };
  };
  const whole = (n: number) => Math.round(n).toLocaleString(locale);
  const dollars = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 4,
  });
  return [
    meter("Tokens", run.usage.tokens, run.budget.max_tokens, whole),
    meter("Cost", run.usage.cost_usd, run.budget.max_cost_usd, (n) => dollars.format(n)),
    meter("Time", run.usage.wall_s, run.budget.max_wall_s, (n) => `${whole(n)} s`),
  ];
}

/** The plan in columns: each step after everything it waits for. */
export function levels(steps: RunStep[]): RunStep[][] {
  const byId = new Map(steps.map((step) => [step.id, step]));
  const depths = new Map<string, number>();
  const depth = (step: RunStep, seen: ReadonlySet<string>): number => {
    const known = depths.get(step.id);
    if (known !== undefined) return known;
    if (seen.has(step.id)) return 0;
    const path = new Set([...seen, step.id]);
    const needs = step.depends_on ?? [];
    // The first step plans the others (ADR-0051), so it stands in a column before them.
    const before = (needs.length > 0 || step.id === "plan" ? needs : ["plan"]).flatMap(
      (id) => byId.get(id) ?? [],
    );
    const found = Math.max(0, ...before.map((parent) => depth(parent, path) + 1));
    depths.set(step.id, found);
    return found;
  };
  const columns = new Map<number, RunStep[]>();
  for (const step of steps) {
    const at = depth(step, new Set());
    columns.set(at, [...(columns.get(at) ?? []), step]);
  }
  return [...columns].sort(([a], [b]) => a - b).map(([, column]) => column);
}

function logLine(text: string): string | null {
  // "orders: {json}" as Loki returned it. Long lines lose their middle, so fall back to fields.
  const first = text.slice(text.indexOf("{")).split("\n")[0] ?? "";
  let fields: Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(first);
    fields = typeof parsed === "object" && parsed !== null ? { ...parsed } : {};
  } catch {
    const names = ["service", "message", "detail", "route", "query"];
    fields = Object.fromEntries(
      names.map((n) => [n, first.match(new RegExp(`"${n}": ?"((?:[^"\\\\]|\\\\.)*)`))?.[1]]),
    );
  }
  if (!fields.message) return null;
  const error = typeof fields.error === "string" ? fields.error.trim().split("\n").pop() : "";
  const ms = fields.ms ?? fields.duration_ms;
  const extra = [
    fields.detail,
    error,
    fields.detail ? "" : fields.route,
    fields.query,
    fields.status && `status ${String(fields.status)}`,
    ms && `${Math.round(Number(ms))} ms`,
  ].filter(Boolean);
  const service = fields.service ? `${String(fields.service)}: ` : "";
  return `${service}${String(fields.message)}${extra.length ? ` (${extra.join(", ")})` : ""}`;
}

function metricLine(text: string): string | null {
  const pick = (name: string) => text.match(new RegExp(`\\b${name} (-?[\\d.]+(?:e[+-]?\\d+)?)`))?.[1];
  const [last, least, most, mean] = ["last", "min", "max", "mean"].map(pick);
  if (least === undefined || most === undefined) return null;
  const show = (value: string) => Number(Number(value).toPrecision(3)).toLocaleString("en");
  const start = last === undefined ? "Measured" : `${show(last)} at the end,`;
  const average = mean === undefined ? "" : `, ${show(mean)} on average`;
  return `${start} between ${show(least)} and ${show(most)}${average}`;
}

/** A log line or metric summary in words. The evidence keeps the original text. */
export function readable(source: string, summary: string): string {
  if (LOGS.has(source)) return logLine(summary) ?? summary;
  if (METRICS.has(source)) return metricLine(summary) ?? summary;
  return summary;
}

const EVENTS: ReadonlyMap<string, (e: RunEvent) => string> = new Map<
  string,
  (e: RunEvent) => string
>([
  ["run_started", (e) => (e.resumed ? "Run resumed by a worker" : "Run started")],
  ["step_started", (e) => `${e.step_id} started (attempt ${e.attempt})`],
  ["step_finished", (e) => `${e.step_id} finished${e.reused ? " (from checkpoint)" : ""}`],
  ["step_retrying", (e) => `${e.step_id} failed attempt ${e.attempt}, retrying: ${e.error}`],
  ["step_failed", (e) => `${e.step_id} failed: ${e.error}`],
  ["step_skipped", (e) => `${e.step_id} skipped: ${e.reason}`],
  [
    "tool_called",
    (e) =>
      `${e.step_id} called ${e.tool}: ${
        e.error ? `error ${e.error}` : `${e.items} items${e.truncated ? ", cut" : ""}`
      }`,
  ],
  ["claim_dropped", (e) => `${e.step_id} dropped a claim: ${e.reason}`],
  ["steps_added", (e) => `${e.step_id} added ${String(e.added)}`],
  ["claim_rejected", (e) => `Critic rejected a claim: ${e.reason}`],
  ["approval_requested", (e) => `${e.step_id} proposed a tested fix; waiting for a decision`],
  ["fix_decided", (e) => `Fix ${e.decision}`],
  ["run_finished", (e) => `Run ${words(String(e.status))}${e.reason ? `: ${e.reason}` : ""}`],
]);

export const EVENT_KINDS = [...EVENTS.keys()];

export function describeEvent(event: RunEvent): string {
  return EVENTS.get(event.kind)?.(event) ?? event.kind;
}
