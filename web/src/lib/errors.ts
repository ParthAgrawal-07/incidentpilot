/**
 * Error tracking in the browser (ADR-0062). Off unless NEXT_PUBLIC_SENTRY_DSN is set. The code that
 * talks to Sentry is loaded with the first error, so a visit without one downloads nothing more.
 */
const DSN = process.env.NEXT_PUBLIC_SENTRY_DSN ?? "";

/** A page that keeps failing must not use up the free plan. */
const MOST = 5;

/** The address that reports go to, for the Content-Security-Policy. Empty: error tracking is off. */
export function reportsTo(dsn = DSN): string {
  if (!URL.canParse(dsn)) return "";
  const { protocol, username, host } = new URL(dsn);
  return protocol === "https:" && username ? `https://${host}` : "";
}

let sent = 0;

export function report(error: unknown): void {
  if (!(error instanceof Error) || error.name === "AbortError") return;
  if (sent >= MOST || !reportsTo()) return;
  sent += 1;
  import("./sentry").then(
    ({ send }) => send(DSN, error),
    () => {}, // offline, or blocked by the browser: the page matters more than the report
  );
}
