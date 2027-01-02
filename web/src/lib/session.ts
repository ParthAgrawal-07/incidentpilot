import "server-only";

import { cookies } from "next/headers";
import { cache } from "react";

import { nextPage } from "./api";
import { API_ORIGIN } from "./origin";
import type { Account, HistoryEntry, Plan, Site } from "./types";

const SESSION = "__Host-incidentpilot";

/** Asks the API as the person whose request this is. Null: signed out. Throws: no answer. */
async function ask(path: string): Promise<Response | null> {
  const session = (await cookies()).get(SESSION)?.value;
  if (!session) return null;
  const response = await fetch(`${API_ORIGIN}${path}`, {
    headers: { Cookie: `${SESSION}=${session}`, Accept: "application/json" },
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (response.status === 401 || response.status === 404) return null;
  if (!response.ok) throw new Error(`${path} answered ${response.status}`);
  return response;
}

/** Who is signed in. A page must still open when the API is down, so that counts as nobody. */
export const currentAccount = cache(async (): Promise<Account | null> => {
  try {
    const response = await ask("/v1/account");
    return response && ((await response.json()) as Account);
  } catch {
    return null;
  }
});

/** The plan of the person signed in, or null when the API does not say. */
export async function currentPlan(): Promise<Plan | null> {
  try {
    const response = await ask("/v1/account/plan");
    return response && ((await response.json()) as Plan);
  } catch {
    return null;
  }
}

/** What the site may offer. When the API does not say, it offers what works without it. */
export const whatIsOn = cache(async (): Promise<Site> => {
  try {
    const response = await fetch(`${API_ORIGIN}/v1/site`, {
      next: { revalidate: 30 },
      signal: AbortSignal.timeout(3000),
    });
    if (response.ok) return (await response.json()) as Site;
  } catch {
    // Said below.
  }
  return { own_incidents: false, free_first: false };
});

export interface HistoryPage {
  runs: HistoryEntry[];
  /** Where the browser finds the next page; null when there is none. */
  older: string | null;
}

/** ``preset``: only the investigations of that failure. */
export async function history(preset?: string): Promise<HistoryPage | null> {
  const only = preset ? `?preset=${encodeURIComponent(preset)}` : "";
  const response = await ask(`/v1/account/runs${only}`);
  if (!response) return null;
  const runs = (await response.json()) as HistoryEntry[];
  return { runs, older: nextPage(response.headers.get("link")) };
}
