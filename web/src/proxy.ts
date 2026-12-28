import { NextResponse, type NextRequest } from "next/server";

import { reportsTo } from "@/lib/errors";

/**
 * A Content-Security-Policy with a fresh nonce for every page. Next.js starts each page with
 * inline scripts; the nonce allows those and no others, so injected script cannot read the
 * password or API key someone is typing.
 */
export function policy(nonce: string, development = false, errors = reportsTo()): string {
  return [
    "default-src 'none'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${development ? " 'unsafe-eval'" : ""}`,
    `style-src 'self'${development ? " 'unsafe-inline'" : ""}`,
    `connect-src 'self'${errors && ` ${errors}`}`,
    "img-src 'self'",
    "font-src 'self'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}

export function proxy(request: NextRequest): NextResponse {
  const nonce = btoa(crypto.randomUUID());
  const csp = policy(nonce, process.env.NODE_ENV === "development");
  const headers = new Headers(request.headers);
  headers.set("Content-Security-Policy", csp); // where Next.js looks for the nonce
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

export const config = {
  matcher: [{ source: "/((?!v1/|_next/static|_next/image|shots/|icon.svg).*)" }],
};
