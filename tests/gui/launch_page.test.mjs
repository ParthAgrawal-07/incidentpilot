// The launch page in a real DOM (jsdom, see run_page_dom.test.mjs): what a visitor sees while
// the demo is free, running, used up or offline (ADR-0036).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(new URL("../../tools/mermaid-check/package.json", import.meta.url));
const { JSDOM } = require("jsdom");
const web = (name) => readFileSync(new URL(`../../web/${name}`, import.meta.url), "utf8");
const EXAMPLES = [{ id: "charges-fail", title: "T", alert: "A", finding: "<b>claim</b>", verdict: "V", facts: "F" }];
const FREE = { presets: [], current: null, daily_limit: 5, own_key: true, error: null };
const at = (stage, run_id = null) => ({ ...FREE, current: { preset: "stock-is-slow", stage, run_id } });

async function page(status, post = { status: 202, body: at("warming_up") }) {
  const dom = new JSDOM(web("index.html"), { url: "https://site.test/", runScripts: "outside-only" });
  const { window } = dom;
  const sent = [];
  window.CSS = { escape: (text) => text };
  window.fetch = async (url, options = {}) => {
    if (options.method === "POST") {
      sent.push(JSON.parse(options.body));
      return { ok: post.status < 400, status: post.status, json: async () => post.body };
    }
    if (String(url).startsWith("/examples")) return { ok: true, json: async () => EXAMPLES };
    if (!status) throw new Error("offline");
    return { ok: true, status: 200, json: async () => status };
  };
  window.eval(web("site.js"));
  window.document.dispatchEvent(new window.Event("DOMContentLoaded"));
  await new Promise((resolve) => setTimeout(resolve, 20));
  return { window, sent, $: (id) => window.document.getElementById(id) };
}

test("a free demo can be started with the picked failure", async () => {
  const { window, sent, $ } = await page(FREE);
  assert.equal($("start").disabled, false);
  assert.equal($("steps").hidden, true);
  $("demo").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.deepEqual(sent, [{ preset: "charges-fail" }]);
  assert.equal($("steps").hidden, false);
  assert.equal($("start").textContent, "Preparing the incident");
  window.close();
});

test("another visitor's demo can be watched once its run exists", async () => {
  const { window, $ } = await page(at("investigating", "r1"));
  assert.equal($("start").textContent, "Watch the investigation");
  assert.equal($("start").disabled, false);
  assert.equal(window.document.querySelector(".map .broken").dataset.service, "inventory");
  assert.equal(window.document.querySelector("[aria-current]").dataset.stage, "investigating");
  window.close();
});

test("the limit and an offline server both point to the recordings", async () => {
  const full = await page(FREE, { status: 429, body: {} });
  full.$("demo").dispatchEvent(new full.window.Event("submit", { cancelable: true }));
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.match(full.$("demo-note").textContent, /used up.*own Groq key.*recorded investigation/s);
  full.window.close();
  const offline = await page(null);
  assert.equal(offline.$("start").disabled, true);
  assert.match(offline.$("demo-note").textContent, /offline .* recorded investigations/s);
  offline.window.close();
});

test("a visitor's own key is checked, sent once and cleared", async () => {
  const { window, sent, $ } = await page(FREE);
  const submit = async () => {
    $("demo").dispatchEvent(new window.Event("submit", { cancelable: true }));
    await new Promise((resolve) => setTimeout(resolve, 20));
  };
  $("own-key").open = true;
  $("groq-key").value = "not-a-key";
  await submit();
  assert.deepEqual(sent, []);
  assert.match($("demo-note").textContent, /does not look like/);
  const key = "gsk_" + "a".repeat(30);
  $("groq-key").value = ` ${key} `;
  await submit();
  assert.deepEqual(sent, [{ preset: "charges-fail", groq_api_key: key }]);
  assert.equal($("groq-key").value, "");
  assert.equal(window.localStorage.length + window.sessionStorage.length, 0);
  window.close();
});

test("a refused key says so, and the box is hidden where keys are not taken", async () => {
  const { window, $ } = await page(FREE, { status: 422, body: {} });
  $("own-key").open = true;
  $("groq-key").value = "gsk_" + "a".repeat(30);
  $("demo").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.match($("demo-note").textContent, /did not accept this key/);
  assert.equal($("start").disabled, false);
  window.close();
  const off = await page({ ...FREE, own_key: false });
  assert.equal(off.$("own-key").hidden, true);
  off.window.close();
});

test("recorded findings are shown as text, never as HTML", async () => {
  const { window, $ } = await page(FREE);
  assert.equal($("example-list").querySelector("mark").textContent, "<b>claim</b>");
  assert.equal($("example-list").querySelector("b"), null);
  window.close();
});
