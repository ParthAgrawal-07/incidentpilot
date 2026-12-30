/** What someone typed or picked, kept in this tab until it is closed, so that a reload or a look at the
 *  mail app does not lose it. Never a password, a code or a key. */
export type Draft = "email" | "preset";

const PREFIX = "incidentpilot:draft:";

export function draft(name: Draft): string {
  try {
    return sessionStorage.getItem(PREFIX + name) ?? "";
  } catch {
    return ""; // storage can be switched off
  }
}

export function keepDraft(name: Draft, value: string): void {
  try {
    if (value) sessionStorage.setItem(PREFIX + name, value);
    else sessionStorage.removeItem(PREFIX + name);
  } catch {
    // Then it is only not kept.
  }
}
