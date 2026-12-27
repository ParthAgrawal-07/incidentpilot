// @vitest-environment node
import { NextRequest } from "next/server";
import { expect, it } from "vitest";

import nextConfig from "../next.config";
import { policy, proxy } from "./proxy";

it("allows only this site's scripts and the page's own nonce", () => {
  const csp = policy("abc");
  expect(csp).toContain("script-src 'self' 'nonce-abc' 'strict-dynamic';");
  expect(csp).toContain("default-src 'none'");
  expect(csp).toContain("frame-ancestors 'none'");
  expect(csp).not.toContain("unsafe");
});

it("lets reports out only where errors are tracked", () => {
  expect(policy("abc")).toContain("connect-src 'self';");
  expect(policy("abc", false, "https://o1.ingest.sentry.io")).toContain(
    "connect-src 'self' https://o1.ingest.sentry.io;",
  );
});

it("gives every page a new nonce", () => {
  const ask = () => proxy(new NextRequest("https://site.test/")).headers.get("Content-Security-Policy");
  expect(ask()).toMatch(/'nonce-[\w+/=]{20,}'/);
  expect(ask()).not.toBe(ask());
});

it("forwards only the public API routes, over HTTPS", async () => {
  const rewrites = (await nextConfig.rewrites?.()) ?? [];
  if (!Array.isArray(rewrites)) throw new Error("expected a list");
  expect(rewrites.map((r) => r.source).toSorted()).toEqual([
    "/v1/account",
    "/v1/account/:path*",
    "/v1/auth/:path*",
    "/v1/demo",
    "/v1/demo/runs",
    "/v1/runs/:path*",
  ]);
  for (const { source, destination } of rewrites) {
    expect(destination).toMatch(/^https:\/\//);
    expect(destination.endsWith(source)).toBe(true);
  }
});
