"use client";

import { useSyncExternalStore } from "react";

const never = () => () => undefined;

interface LocalTimeProps {
  at: string;
  /** "time" for a moment in a story, "both" for a list over several days. */
  show?: "time" | "date" | "both";
}

/** A time in the reader's own time zone, which the server does not know. */
export function LocalTime({ at, show = "time" }: LocalTimeProps) {
  const inBrowser = useSyncExternalStore(never, () => true, () => false);
  const options: Intl.DateTimeFormatOptions =
    show === "time"
      ? { timeStyle: "medium" }
      : show === "date"
        ? { dateStyle: "medium" }
        : { dateStyle: "medium", timeStyle: "short" };
  const text = new Intl.DateTimeFormat(inBrowser ? undefined : "en", {
    ...options,
    ...(inBrowser ? {} : { timeZone: "UTC" }),
  }).format(new Date(at));
  return <time dateTime={at}>{text}</time>;
}
