"use client";

import { useEffect } from "react";

import { report } from "@/lib/errors";

import "./globals.css";

/** For an error in the layout itself, so it uses nothing of the layout. Dark, like the site's default. */
export default function GlobalError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => report(error), [error]);
  return (
    <html lang="en">
      <body>
        <title>IncidentPilot could not load</title>
        <main className="wrap history">
          <div className="empty">
            <h1>IncidentPilot could not load</h1>
            <p className="lead">Something went wrong on our side. Nothing was lost.</p>
            <button type="button" onClick={retry}>
              Try again
            </button>
          </div>
        </main>
      </body>
    </html>
  );
}
