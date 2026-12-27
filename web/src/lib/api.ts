/** Calls from the browser. They go to this site's own address, which forwards them to the API. */

export interface Answer<T> {
  ok: boolean;
  status: number;
  data: T | null;
  /** The address of the next page of a list, or null when this was the last one. */
  next: string | null;
  /** The kind of problem the API named, e.g. "wrong-code"; empty when there was none. */
  problem: string;
  /** The fields the API refused, by name; empty when it named none. */
  fields: string[];
}

const NO_CONNECTION: Answer<never> = { ok: false, status: 0, data: null, next: null, problem: "offline", fields: [] };

/** The rel="next" address of a Link header. Only an address on this site is followed. */
export function nextPage(link: string | null): string | null {
  return /<(\/[^/>][^>]*)>;\s*rel="next"/.exec(link ?? "")?.[1] ?? null;
}

/** The field names in a problem document's ``errors`` (each ``loc`` is a path like body, email). */
function refusedFields(data: unknown): string[] {
  if (typeof data !== "object" || data === null || !("errors" in data)) return [];
  if (!Array.isArray(data.errors)) return [];
  return data.errors.flatMap((error: { loc?: unknown } | null) => {
    const name: unknown = Array.isArray(error?.loc) ? error.loc.at(-1) : undefined;
    return typeof name === "string" ? [name] : [];
  });
}

export async function callApi<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<Answer<T>> {
  try {
    const response = await fetch(path, {
      cache: "no-store",
      signal,
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      ...(body === undefined ? {} : { method: "POST", body: JSON.stringify(body) }),
    });
    const text = await response.text();
    let data: unknown = null;
    try {
      if (text) data = JSON.parse(text);
    } catch {
      // A proxy can return HTML for an error. Preserve the HTTP status.
      if (response.ok) return NO_CONNECTION;
    }
    if (response.ok) {
      const next = nextPage(response.headers.get("link"));
      return { ok: true, status: response.status, data: data as T, next, problem: "", fields: [] };
    }
    const type =
      typeof data === "object" && data !== null && "type" in data ? String(data.type) : "";
    const problem = type.split(":").pop() ?? "";
    return { ok: false, status: response.status, data: null, next: null, problem, fields: refusedFields(data) };
  } catch {
    return NO_CONNECTION;
  }
}
