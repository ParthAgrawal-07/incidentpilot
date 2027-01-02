/** The parts of the API's answers that this site shows. */

export interface Evidence {
  id?: string | null;
  source: string;
  query: string;
  summary: string;
  observed_at: string;
}

export interface Finding {
  claim: string;
  service?: string | null;
  category?: string | null;
  role?: string | null;
  confidence?: number | null;
  evidence?: Evidence[];
}

export interface Ranked {
  claim: string;
  score: number;
  signals: string[];
}

export interface PlainSummary {
  what_happened: string;
  what_to_do: string;
  how_sure: string;
  seen_before?: string | null;
}

export type Certainty = "high" | "medium" | "low" | "insufficient_evidence";

export interface Verified {
  findings?: Finding[];
  ranking?: Ranked[];
  rejected_claims?: { claim: string; reason: string }[];
  timeline?: { at: string; source: string; summary: string; evidence_id?: string | null }[];
  /** Calibrated from the evidence (ADR-0043); the model's own number is model_confidence. */
  confidence?: number | null;
  certainty?: Certainty | null;
  model_confidence?: number | null;
  insufficient_reasons?: string[];
  adjustments?: string[];
  /** What happened, what to do and how sure, in plain words (ADR-0045). */
  plain?: PlainSummary | null;
}

export interface Alert {
  name: string;
  service: string;
  summary?: string;
  starts_at?: string;
}

export interface Report {
  complete: boolean;
  reviewed: boolean;
  root_cause: Finding | null;
  findings: Finding[];
  alert?: Alert | null;
  verified?: Verified | null;
  configuration_guidance?: string | null;
}

export interface RunStep {
  id: string;
  action: string;
  service?: string | null;
  status: string;
  attempts?: number;
  depends_on?: string[];
  error?: string | null;
}

export interface Run {
  id: string;
  status: string;
  reason?: string | null;
  trace_id?: string | null;
  created_at?: string;
  /** Only the person who started it can open it (ADR-0071). */
  private?: boolean;
  steps: RunStep[];
  usage: { tokens?: number; cost_usd?: string | number; wall_s?: number };
  budget: {
    max_tokens?: number | null;
    max_cost_usd?: string | number | null;
    max_wall_s?: number | null;
  };
}

export type RunEvent = { kind: string; at: string } & Record<string, unknown>;

export type Stage = "warming_up" | "breaking" | "investigating" | "resetting";

export interface DemoStatus {
  current: { preset: string; stage: Stage; run_id: string | null } | null;
  own_key: boolean;
  error: string | null;
}

export interface Account {
  email: string;
  /** Signing in takes a code from an authenticator app as well (ADR-0061). */
  two_factor?: boolean;
  /** This server lets people turn that on. */
  two_factor_offered?: boolean;
  /** They can investigate their own incidents here (ADR-0072). */
  own_incidents?: boolean;
}

/** What an account may do each month, and what it has used (ADR-0073). */
export interface Plan {
  plan: "free" | "pro" | "team";
  per_month: number;
  used: number;
  /** The next one is the free first one. */
  free: boolean;
  key_needed: boolean;
}

/** What is switched on for everybody. */
export interface Site {
  own_incidents: boolean;
  /** A new account's first one needs no Groq key. */
  free_first: boolean;
}

/** One place where the person is signed in (ADR-0068). */
export interface Device {
  id: string;
  /** Such as "Chrome on Windows"; empty when the browser did not say. */
  name: string;
  opened_at: string;
  last_seen_at: string;
  current: boolean;
}

export interface HistoryEntry {
  run_id: string;
  preset: string;
  title: string;
  started_at: string;
  status: string;
  finding: string | null;
  seconds: number;
}
