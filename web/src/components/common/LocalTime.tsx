"use client";

import { useLocale } from "@/lib/useLocale";

interface LocalTimeProps {
  at: string;
  /** "time" for a moment in a story, "both" for a list over several days. */
  show?: "time" | "date" | "both";
}

/** A time in the reader's own time zone, which the server does not know. */
export function LocalTime({ at, show = "time" }: LocalTimeProps) {
  const locale = useLocale();
  const options: Intl.DateTimeFormatOptions =
    show === "time"
      ? { timeStyle: "medium" }
      : show === "date"
        ? { dateStyle: "medium" }
        : { dateStyle: "medium", timeStyle: "short" };
  const text = new Intl.DateTimeFormat(locale, {
    ...options,
    ...(locale ? { timeZone: "UTC" } : {}), // on the server
  }).format(new Date(at));
  return <time dateTime={at}>{text}</time>;
}
