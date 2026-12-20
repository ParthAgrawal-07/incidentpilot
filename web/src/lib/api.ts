/** Calls from the browser. They go to this site's own address, which forwards them to the API. */

export interface Answer<T> {
  ok: boolean;
  status: number;
  data: T | null;
  /** The kind of problem the API named, e.g. "wrong-code"; empty when there was none. */
  problem: string;
}

const NO_CONNECTION: Answer<never> = { ok: false, status: 0, data: null, problem: "offline" };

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
    if (response.ok) return { ok: true, status: response.status, data: data as T, problem: "" };
    const type =
      typeof data === "object" && data !== null && "type" in data ? String(data.type) : "";
    const problem = type.split(":").pop() ?? "";
    return { ok: false, status: response.status, data: null, problem };
  } catch {
    return NO_CONNECTION;
  }
}
