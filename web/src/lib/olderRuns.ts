import type { HistoryEntry } from "./types";

/** What someone added to their history page with "Show older". */
export interface Older {
  seen: HistoryEntry[];
  next: string | null | undefined;
}

const NONE: Older = { seen: [], next: undefined };

/** Only in this tab's memory: it holds what someone investigated, so it is stored nowhere. */
let kept: { owner: string; older: Older } | null = null;

/** The list as this person left it, so that coming back from a report lands in the same place. */
export function olderOf(owner: string): Older {
  return owner !== "" && kept?.owner === owner ? kept.older : NONE;
}

export function keepOlder(owner: string, older: Older): void {
  if (owner !== "") kept = { owner, older };
}

/** For signing out. */
export function forgetOlder(): void {
  kept = null;
}
