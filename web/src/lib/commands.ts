import examples from "@/data/examples/index.json";

import { PRESETS } from "./demo";

export interface Command {
  id: string;
  label: string;
  /** Shown beside the label, and searched as well. */
  group: string;
  /** Where it goes, or else what it does. */
  href?: string;
  action?: "theme" | "sign-out";
}

const go = (group: string, label: string, href: string): Command => ({ id: href, group, label, href });

const PAGES = [
  go("Page", "Front page", "/"),
  go("Page", "Run a live demo", "/#demo"),
  go("Page", "What it does", "/#features"),
  go("Page", "How often it is right", "/#accuracy"),
  go("Page", "Run it on your own services", "/#self-host"),
];

const REPORTS = examples.map(({ id, title }) => go("Recorded report", title, `/run?example=${id}`));

const ACCOUNT = [
  go("Your account", "Your investigations", "/history"),
  ...PRESETS.map(({ id, title }) => go("Your investigations", `Only: ${title}`, `/history?show=${id}`)),
  { id: "sign-out", group: "Your account", label: "Sign out", action: "sign-out" as const },
];

const VISITOR = [
  go("Your account", "Sign in", "/signin"),
  go("Your account", "Create account", "/signin?step=signup"),
  go("Your account", "Reset your password", "/signin?step=forgot"),
];

export function commands(signedIn: boolean, theme: "dark" | "light"): Command[] {
  const other = theme === "dark" ? "light" : "dark";
  return [
    ...PAGES,
    ...(signedIn ? ACCOUNT : VISITOR),
    ...REPORTS,
    { id: "theme", group: "Setting", label: `Use ${other} colours`, action: "theme" },
  ];
}

const RUN_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

/** The commands that hold every word of ``query``, those that start with it first. */
export function search(all: readonly Command[], query: string): Command[] {
  const text = query.trim().toLowerCase();
  if (RUN_ID.test(text)) return [go("Investigation", `Open ${text}`, `/run?run=${text}`)];
  const words = text.split(/\s+/).filter(Boolean);
  const found = all.filter(({ label, group }) => {
    const held = `${label} ${group}`.toLowerCase();
    return words.every((word) => held.includes(word));
  });
  const starts = (one: Command) => Number(one.label.toLowerCase().startsWith(text));
  return text ? found.sort((a, b) => starts(b) - starts(a)) : found;
}
