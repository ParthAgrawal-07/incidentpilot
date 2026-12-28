import {
  BrowserClient,
  defaultStackParser,
  makeFetchTransport,
  Scope,
  type ErrorEvent,
} from "@sentry/browser";

let client: BrowserClient | undefined;

const withoutQuery = (address = "") => address.replace(/[?#].*$/, "");

/** The first line of a message, without email addresses. */
const plain = (text = "") =>
  text.replace(/\n[^]*$/, "").replace(/[^\s@"'<>]+@[^\s@"'<>]+/g, "[email]").slice(0, 200);

/**
 * A new event from a short list of parts, so that nothing else leaves: no address with a run's id
 * in it, no cookies and nothing about the visitor.
 */
export function clean(event: ErrorEvent, path: string): ErrorEvent {
  return {
    type: undefined,
    event_id: event.event_id,
    timestamp: event.timestamp,
    platform: event.platform,
    level: event.level,
    environment: event.environment,
    sdk: event.sdk,
    tags: { service: "incidentpilot-web", page: path },
    exception: {
      values: event.exception?.values?.map(({ type, value, mechanism, stacktrace }) => ({
        type,
        value: plain(value),
        mechanism,
        stacktrace: {
          frames: stacktrace?.frames?.map((frame) => ({
            ...frame,
            filename: withoutQuery(frame.filename),
          })),
        },
      })),
    },
  };
}

export function send(dsn: string, error: Error): void {
  client ??= new BrowserClient({
    dsn,
    environment: "production",
    transport: makeFetchTransport,
    stackParser: defaultStackParser,
    integrations: [],
    dataCollection: { userInfo: false },
    sendClientReports: false,
    beforeSend: (event) => clean(event, location.pathname),
  });
  client.captureException(error, undefined, new Scope());
}
