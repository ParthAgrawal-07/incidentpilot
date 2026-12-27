import type { NextConfig } from "next";

import { API_ORIGIN } from "./src/lib/origin";

/** The routes of the API that the browser may call. The server's Caddyfile allows the same ones. */
const FORWARDED = [
  "/v1/runs/:path*",
  "/v1/demo",
  "/v1/demo/runs",
  "/v1/account",
  "/v1/account/:path*",
  "/v1/auth/:path*",
];

const config: NextConfig = {
  poweredByHeader: false,
  reactStrictMode: true,
  // The Content-Security-Policy is in src/proxy.ts, because it changes with every page.
  headers: async () => [
    {
      source: "/:path*",
      headers: [
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Referrer-Policy", value: "no-referrer" },
        { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
      ],
    },
    {
      // The CDN has these already; this lets the browser keep them too. Their names have no
      // version, so a new picture shows after a day at the latest.
      source: "/shots/:path*",
      headers: [{ key: "Cache-Control", value: "public, max-age=86400, stale-while-revalidate=604800" }],
    },
  ],
  rewrites: async () =>
    FORWARDED.map((source) => ({ source, destination: `${API_ORIGIN}${source}` })),
  redirects: async () => [
    // Links shared before the launch page existed.
    { source: "/", has: [{ type: "query", key: "run" }], destination: "/run", permanent: false },
    { source: "/ui", destination: "/run", permanent: false },
  ],
};

export default config;
