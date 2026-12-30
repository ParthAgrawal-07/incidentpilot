"use client";

import { useEffect, useRef, useState } from "react";

const STOPS = [
  { id: "incident", title: "The answer", text: "The most likely cause, how sure IncidentPilot is, and links to the evidence behind it." },
  { id: "story", title: "What happened when", text: "The code change, the first symptom and the alert, in the order they happened." },
  { id: "evidence", title: "The evidence", text: "Every log line, metric and commit it relied on. Open one to see the original text and the query that found it." },
  { id: "alternatives", title: "What else it looked at", text: "Other explanations, and claims that a second check rejected." },
  { id: "progress", title: "How it got there", text: "Each step of the investigation, with the time and money it took." },
] as const;

const SEEN = "incidentpilot:tour-seen";

function seen(): boolean {
  try {
    return localStorage.getItem(SEEN) !== null;
  } catch {
    return true; // it could not be remembered, so it would be offered on every page
  }
}

/** Shows someone new around a report. It is offered once and can always be started again (ADR-0070). */
export function Tour() {
  const [offered, setOffered] = useState(false);
  const [at, setAt] = useState<number | null>(null);
  const card = useRef<HTMLDivElement>(null);
  const start = useRef<HTMLButtonElement>(null);
  const stop = at === null ? null : STOPS[at];

  useEffect(() => setOffered(!seen()), []);

  useEffect(() => {
    if (!stop) return;
    const section = document.getElementById(stop.id);
    section?.setAttribute("data-toured", "");
    section?.scrollIntoView({ block: "start" });
    card.current?.focus({ preventScroll: true });
    return () => section?.removeAttribute("data-toured");
  }, [stop]);

  function settle() {
    setOffered(false);
    try {
      localStorage.setItem(SEEN, "1");
    } catch {
      // Then it is offered again another time.
    }
  }

  function end() {
    setAt(null);
    start.current?.focus();
  }

  return (
    <>
      <p className={offered ? "tour-offer" : "tour-again"}>
        {offered && <span>First time here? Take a short tour of this report.</span>}
        <button
          ref={start}
          type="button"
          className="link"
          onClick={() => {
            settle();
            setAt(0);
          }}
        >
          Show me around
        </button>
        {offered && (
          <button type="button" className="link" onClick={settle}>
            No, thanks
          </button>
        )}
      </p>
      {stop && at !== null && (
        <div
          ref={card}
          className="tour"
          role="dialog"
          aria-labelledby="tour-title"
          aria-describedby="tour-text"
          tabIndex={-1}
          onKeyDown={(event) => event.key === "Escape" && end()}
        >
          <small>
            {at + 1} of {STOPS.length}
          </small>
          <h2 id="tour-title">{stop.title}</h2>
          <p id="tour-text">{stop.text}</p>
          <div className="tour-buttons">
            {at < STOPS.length - 1 ? (
              <>
                <button type="button" onClick={() => setAt(at + 1)}>
                  Next
                </button>
                {at > 0 && (
                  <button type="button" className="plain" onClick={() => setAt(at - 1)}>
                    Back
                  </button>
                )}
                <button type="button" className="link" onClick={end}>
                  End tour
                </button>
              </>
            ) : (
              <>
                <button type="button" onClick={end}>
                  Done
                </button>
                <button type="button" className="plain" onClick={() => setAt(at - 1)}>
                  Back
                </button>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );
}
