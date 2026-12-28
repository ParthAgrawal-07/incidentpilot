import { afterEach, beforeEach, expect, it, vi } from "vitest";

const DSN = "https://0123456789abcdef0123456789abcdef@o1.ingest.sentry.io/2";
let posts: [string, string][] = [];

beforeEach(() => {
  posts = [];
  vi.resetModules();
  vi.stubGlobal("fetch", async (address: string, options: RequestInit) => {
    posts.push([String(address), String(options.body)]);
    return new Response("{}");
  });
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

async function load(dsn: string) {
  vi.stubEnv("NEXT_PUBLIC_SENTRY_DSN", dsn);
  return import("./errors");
}

const settle = () => new Promise((done) => setTimeout(done, 300));

it("sends nothing while it is off", async () => {
  const { report, reportsTo } = await load("");
  report(new Error("broken"));
  await settle();
  expect(posts).toEqual([]);
  expect(reportsTo()).toBe("");
});

it("takes only a right DSN, so that a mistake cannot open the policy", async () => {
  const { reportsTo } = await load("");
  expect(reportsTo(DSN)).toBe("https://o1.ingest.sentry.io");
  for (const wrong of ["*", "https://sentry.io/2", "http://key@sentry.io/2", "javascript:alert(1)"]) {
    expect(reportsTo(wrong)).toBe("");
  }
});

it("reports the error and its place, and nothing about the visitor", async () => {
  window.history.pushState({}, "", "/run?run=secret-run-id");
  document.cookie = "who=ada";
  const { report } = await load(DSN);
  report(new Error("no answer for ada@example.org\nsecond line"));
  await vi.waitFor(() => expect(posts).toHaveLength(1));
  const [address, body] = posts[0] ?? ["", ""];
  expect(address).toContain("https://o1.ingest.sentry.io/api/2/envelope/");
  expect(body).toContain("no answer for [email]");
  expect(body).toContain('"page":"/run"');
  expect(body).toContain("errors.test.ts");
  for (const secret of ["ada", "secret-run-id", "second line", navigator.userAgent]) {
    expect(body).not.toContain(secret);
  }
});

it("reports at most five errors a page, and no cancelled requests", async () => {
  const { report } = await load(DSN);
  report(new DOMException("stopped", "AbortError"));
  report("a string");
  report(null);
  for (let n = 0; n < 9; n++) report(new Error(`broken ${n}`));
  await settle();
  expect(posts).toHaveLength(5);
});
