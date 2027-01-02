import type { DemoStatus, Stage } from "./types";

/** The failures the API offers; a Python test checks that both lists are the same. */
export const PRESETS = [
  {
    id: "charges-fail",
    service: "payments",
    title: "Charges are failing",
    symptom: "Shoppers reach the checkout, but payments returns errors.",
  },
  {
    id: "stock-is-slow",
    service: "inventory",
    title: "Stock checks are slow",
    symptom: "Every order still works, but inventory takes far too long.",
  },
  {
    id: "orders-time-out",
    service: "orders",
    title: "Orders are timing out",
    symptom: "Orders gives up on requests. Is it really orders at fault?",
  },
] as const;

/** What the history calls someone's own incidents (api/incidents.py). */
export const OWN = { id: "own", title: "Your own incidents" } as const;

export const STAGES: readonly { id: Stage; label: string }[] = [
  { id: "warming_up", label: "Sending normal shoppers" },
  { id: "breaking", label: "Breaking the shop" },
  { id: "investigating", label: "Investigating the alert" },
];

export const GROQ_KEY = /^gsk_[A-Za-z0-9]{20,200}$/;

export interface DemoView {
  /** The demo is under way: the choices are fixed and the stages are shown. */
  stage: Stage | null;
  button: string;
  disabled: boolean;
  note: string;
}

export function runUrl(runId: string, preset: string): string {
  return `/run?run=${encodeURIComponent(runId)}&demo=${encodeURIComponent(preset)}`;
}

/** What the demo box says. ``mine``: this visitor started the demo in progress. */
export function demoView(status: DemoStatus, mine: boolean): DemoView {
  const { current } = status;
  if (!current) {
    return {
      stage: null,
      button: "Break the shop",
      disabled: false,
      note: status.error
        ? `${status.error} Try again.`
        : "Takes about two to six minutes. Nothing real is harmed.",
    };
  }
  if (current.stage === "resetting") {
    return {
      stage: null,
      button: "Putting the shop back",
      disabled: true,
      note: "The last demo just ended. The shop is ready again in about a minute.",
    };
  }
  if (current.run_id) {
    return {
      stage: current.stage,
      button: "Watch the investigation",
      disabled: false,
      note: mine
        ? "Opening the investigation."
        : "Someone is running a demo right now. You can watch it.",
    };
  }
  return {
    stage: current.stage,
    button: mine ? "Preparing the incident" : "Demo in progress",
    disabled: true,
    note: mine
      ? "The investigation opens here in about a minute."
      : "Someone just started a demo. You can watch it in a moment.",
  };
}

/** What to say when a demo did not start. */
export function refusal(status: number, ownKey: boolean): string {
  if (status === 429) {
    return ownKey
      ? "You have reached today's limit for demos on your own key. Open a recorded investigation below."
      : "Today's free demos are used up. Use your own Groq key, or open a recorded investigation below.";
  }
  if (ownKey && status === 422) return "Groq did not accept this key. Check it and try again.";
  if (ownKey && status === 503) return "Groq could not check this key. Try again in a moment.";
  return "The demo did not start. Check your connection and try again.";
}
