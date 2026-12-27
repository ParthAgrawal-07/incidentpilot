import { report } from "@/lib/errors";

// Next.js runs this file before the page starts (ADR-0062).
addEventListener("error", (event) => report(event.error));
addEventListener("unhandledrejection", (event) => report(event.reason));
