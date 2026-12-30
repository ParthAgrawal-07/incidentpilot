import { useSyncExternalStore } from "react";

const never = () => () => undefined;

/**
 * How the reader's own browser writes dates, numbers and money (``undefined`` is Intl's word for that).
 * The server does not know it, so the page starts in English and changes once it runs.
 */
export function useLocale(): string | undefined {
  return useSyncExternalStore(never, () => undefined, () => "en");
}
