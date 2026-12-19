import "server-only";

import { cookies } from "next/headers";
import { cache } from "react";

import { API_ORIGIN } from "./origin";
import type { Account, HistoryEntry } from "./types";

const SESSION = "__Host-incidentpilot";

/** Asks the API as the person whose request this is. Null: signed out. Throws: no answer. */
async function asVisitor<T>(path: string): Promise<T | null> {
  const session = (await cookies()).get(SESSION)?.value;
  if (!session) return null;
  const response = await fetch(`${API_ORIGIN}${path}`, {
    headers: { Cookie: `${SESSION}=${session}`, Accept: "application/json" },
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (response.status === 401 || response.status === 404) return null;
  if (!response.ok) throw new Error(`${path} answered ${response.status}`);
  return (await response.json()) as T;
}

/** Who is signed in. A page must still open when the API is down, so that counts as nobody. */
export const currentAccount = cache(async (): Promise<Account | null> => {
  try {
    return await asVisitor<Account>("/v1/account");
  } catch {
    return null;
  }
});

export function history(): Promise<HistoryEntry[] | null> {
  return asVisitor<HistoryEntry[]>("/v1/account/runs");
}
