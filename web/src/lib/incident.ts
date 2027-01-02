/** The form for someone's own incident (ADR-0072): what it holds, checks and sends. */
import { GROQ_KEY } from "./demo";

export interface Incident {
  title: string;
  service: string;
  /** As a datetime-local field holds it: in the browser's own time zone. */
  started: string;
  summary: string;
  calls: string;
  logs: string;
  metrics: string;
  changes: string;
  key: string;
}

export type Wrong = Partial<Record<keyof Incident, string>>;

/** The fields in the order they stand on the page. */
export const FIELDS: readonly (keyof Incident)[] = [
  "logs", "title", "service", "started", "metrics", "changes", "calls", "summary", "key",
];

/** What the API takes (domain/material.py). A Python test checks that the numbers are the same. */
export const MOST = { logs: 200000, metrics: 60000, changes: 30000, calls: 6 } as const;

export const EMPTY: Incident = {
  title: "", service: "", started: "", summary: "", calls: "", logs: "", metrics: "", changes: "", key: "",
};

const two = (value: number) => String(value).padStart(2, "0");

/** A moment as a datetime-local field wants it, to the minute. */
export function localMinute(at: Date): string {
  const day = `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}`;
  return `${day}T${two(at.getHours())}:${two(at.getMinutes())}`;
}

export const callsOf = (text: string): string[] =>
  text.split(",").map((name) => name.trim()).filter(Boolean);

const tooLong = (text: string, most: number) =>
  text.length > most
    ? `This is ${text.length.toLocaleString("en")} characters. The most is ${most.toLocaleString("en")}: keep the part around the start.`
    : undefined;

const TROUBLE = /\b(fatal|panic|critical|error|exception|traceback)\b/i;

/** The part of a long file around its first error, in whole lines. All of it when it is short. */
export function fit(text: string, most: number): { text: string; cut: boolean } {
  if (text.length <= most) return { text, cut: false };
  const found = text.search(TROUBLE);
  const near = found < 0 ? text.length : found - Math.floor(most / 4);
  const from = Math.max(0, Math.min(near, text.length - most));
  const part = text.slice(from, from + most);
  const first = from === 0 ? 0 : part.indexOf("\n") + 1;
  const last = from + most >= text.length ? part.length : part.lastIndexOf("\n") + 1;
  return { text: last > first ? part.slice(first, last) : part, cut: true };
}

/** ``keyNeeded``: the person's plan does not include the model. */
export function check(incident: Incident, keyNeeded = true): Wrong {
  const wrong: Wrong = {};
  if (incident.title.trim().length < 3) wrong.title = "Say in a few words what went wrong.";
  if (!/[a-z0-9]/i.test(incident.service)) wrong.service = "Name the service that is in trouble.";
  if (Number.isNaN(Date.parse(incident.started))) wrong.started = "Say when it began.";
  if (callsOf(incident.calls).length > MOST.calls) wrong.calls = `Name ${MOST.calls} at most.`;
  if (!incident.logs.trim() && !incident.metrics.trim()) {
    wrong.logs = "Add a log file or paste some lines. There is nothing to read without them.";
  }
  for (const name of ["logs", "metrics", "changes"] as const) {
    const long = tooLong(incident[name], MOST[name]);
    if (long) wrong[name] = long;
  }
  if (keyNeeded && !GROQ_KEY.test(incident.key.trim())) {
    wrong.key = incident.key.trim()
      ? "That does not look like a Groq key. It starts with gsk_."
      : "Add a Groq key. It pays for the reading.";
  }
  return wrong;
}

export function body(incident: Incident): Record<string, unknown> {
  return {
    title: incident.title.trim(),
    service: incident.service.trim(),
    started_at: new Date(incident.started).toISOString(),
    summary: incident.summary.trim(),
    calls: callsOf(incident.calls),
    logs: incident.logs,
    metrics: incident.metrics,
    changes: incident.changes,
    ...(incident.key.trim() ? { groq_api_key: incident.key.trim() } : {}),
  };
}

const NAMES: Record<string, keyof Incident> = { started_at: "started", groq_api_key: "key" };

/** What the API's answer says about the fields, and what it says about the whole. */
export function refused(status: number, problem: string, fields: string[]): { wrong: Wrong; text: string } {
  if (problem === "key-refused") {
    return { wrong: { key: "Groq did not accept this key. Check it and try again." }, text: "" };
  }
  if (problem === "key-needed") {
    return { wrong: { key: "Add a Groq key. It pays for the reading." }, text: "" };
  }
  if (problem === "wrong-start") {
    return { wrong: { started: "Pick a time in the last 60 days." }, text: "" };
  }
  const named = fields
    .map((field) => NAMES[field] ?? field)
    .filter((field): field is keyof Incident => field in EMPTY);
  if (status === 422 && named.length) {
    return { wrong: Object.fromEntries(named.map((field) => [field, "Check this."])), text: "" };
  }
  const texts: Record<string, string> = {
    "signed-out": "You are signed out. Sign in again in another tab, then come back here.",
    "incident-running": "Your last investigation is still running. Start this one when it has finished.",
    "incident-limit": "You have reached today's limit. You can start the next one tomorrow.",
    "free-taken": "Today's free investigations are all taken. Come back tomorrow, or add your own Groq key above.",
    "plan-limit": "Your plan's investigations for this month are used up. They start again on the 1st.",
    "incidents-off": "This is switched off for now. Nothing was sent to the investigation.",
    "key-check-failed": "Groq could not check your key. Try again in a moment.",
    "queue-full": "Too many investigations are waiting. Try again in a minute.",
  };
  const text = texts[problem] ?? "The investigation did not start. Check your connection and try again.";
  return { wrong: {}, text };
}

/** An incident to try the form with. Its times are counted from ``now``. */
export function example(now: Date): Incident {
  const start = new Date(now.getTime() - 20 * 60000);
  start.setSeconds(0, 0);
  const at = (seconds: number) =>
    new Date(start.getTime() + seconds * 1000).toISOString().replace(".000", "");
  const logs = [
    `${at(-240)} INFO checkout request handled route=/pay status=200 ms=84`,
    `${at(-65)} INFO payments config reloaded fee_percent=-5`,
    `${at(4)} ERROR payments: unhandled error route=/charge`,
    "Traceback (most recent call last):",
    '  File "fees.py", line 41, in total',
    "ValueError: fee_percent must be between 0 and 100, got -5",
    `${at(5)} ERROR checkout call to payments failed status=500 route=/pay`,
    `${at(9)} ERROR payments: unhandled error route=/charge`,
    "ValueError: fee_percent must be between 0 and 100, got -5",
    `${at(10)} ERROR checkout call to payments failed status=500 route=/pay`,
    `${at(31)} WARN checkout retrying payments attempt=3`,
  ];
  const rows = [-180, -120, -60, 0, 60, 120, 180].map((seconds) => {
    const broken = seconds >= 0;
    return `${at(seconds)},${broken ? 46 + (seconds % 7) : 0.2},${broken ? 97 : 0.1},${broken ? 210 : 84}`;
  });
  return {
    ...EMPTY,
    title: "Payments are failing at checkout",
    service: "checkout",
    started: localMinute(start),
    summary: "Shoppers see an error when they pay. Nobody has deployed checkout today.",
    calls: "payments, inventory",
    logs: logs.join("\n"),
    metrics: ["time,checkout error rate (%),payments error rate (%),checkout p95 latency (ms)", ...rows].join("\n"),
    changes: `${at(-70)} payments: move the fee settings to the config service`,
  };
}
