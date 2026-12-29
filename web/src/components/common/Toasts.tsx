"use client";

import { useEffect, useState, useSyncExternalStore } from "react";

import { current, dismiss, onServer, subscribe, type Toast } from "@/lib/toast";

const SHOWN_MS = 6000;
/** Longer when there is something to press. */
const WITH_ACTION_MS = 12000;

function Message({ toast }: { toast: Toast }) {
  const [held, setHeld] = useState(false);
  const { id, action } = toast;

  useEffect(() => {
    if (held) return; // someone is reading it or about to press its button
    const timer = setTimeout(() => dismiss(id), action ? WITH_ACTION_MS : SHOWN_MS);
    return () => clearTimeout(timer);
  }, [held, id, action]);

  return (
    <div
      className="toast"
      onMouseEnter={() => setHeld(true)}
      onMouseLeave={() => setHeld(false)}
      onFocus={() => setHeld(true)}
      onBlur={() => setHeld(false)}
    >
      <p>{toast.text}</p>
      {action && (
        <button
          type="button"
          className="undo"
          onClick={() => {
            dismiss(id);
            action.run();
          }}
        >
          {action.label}
        </button>
      )}
      <button type="button" aria-label="Close this message" data-tip="Close" onClick={() => dismiss(id)}>
        <span aria-hidden="true">✕</span>
      </button>
    </div>
  );
}

/** Both lists are always on the page: a screen reader only follows a list it already knows. */
export function Toasts() {
  const toasts = useSyncExternalStore(subscribe, current, onServer);
  const show = (bad: boolean) =>
    toasts.filter((toast) => toast.bad === bad).map((toast) => <Message key={toast.id} toast={toast} />);
  return (
    <section className="toasts" aria-label="Messages">
      <div role="status">{show(false)}</div>
      <div role="alert">{show(true)}</div>
    </section>
  );
}
