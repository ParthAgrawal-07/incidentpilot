/** Short messages at the edge of the page. They outlive the page that sent them, because the list is
 *  here and components/common/Toasts.tsx is part of the layout. */

export interface Toast {
  id: number;
  text: string;
  /** Something went wrong: screen readers say it at once. */
  bad: boolean;
  /** A button on the message, for example Undo. Pressing it also closes the message. */
  action?: { label: string; run: () => void };
}

const MOST = 3;
let toasts: readonly Toast[] = [];
let last = 0;
const listeners = new Set<() => void>();

function set(next: readonly Toast[]): void {
  toasts = next;
  for (const listener of listeners) listener();
}

export function toast(text: string, more: Partial<Pick<Toast, "bad" | "action">> = {}): number {
  last += 1;
  const next: Toast = { id: last, text, bad: more.bad ?? false, action: more.action };
  // The same words twice would only be noise, unless each has a button for its own thing.
  set([...toasts.filter((old) => old.action || old.text !== text), next].slice(-MOST));
  return next.id;
}

export function dismiss(id: number): void {
  if (toasts.some((one) => one.id === id)) set(toasts.filter((one) => one.id !== id));
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export const current = (): readonly Toast[] => toasts;
const NONE: readonly Toast[] = [];
export const onServer = (): readonly Toast[] => NONE;
