// The run page drawn in a real DOM (jsdom, installed for the diagram check: run
// `cd tools/mermaid-check && npm ci` first). Loads index.html, runs app.js against stubbed API
// answers and checks what a responder sees and can reach with the keyboard (IP-35).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(new URL("../../tools/mermaid-check/package.json", import.meta.url));
const { JSDOM } = require("jsdom");
const ui = (name) => readFileSync(new URL(`../../src/incidentpilot/api/ui/${name}`, import.meta.url), "utf8");

const ev = (id, source, at, summary) => ({ id, source, query: `q ${id}`, summary, observed_at: at });
const DEPLOY = ev("commit:abc", "git", "2026-12-18T11:50:00Z", "fee is a fraction now");
const ERRORS = ev("log:1", "loki", "2026-12-18T12:01:00Z", "ERROR InvalidConfigError\n12:00:59Z GET /charge 200");
const CAUSE = { claim: "A commit broke the fee", service: "payments", category: "code_change",
  role: "cause", confidence: 0.85, step_id: "code-payments", evidence: [DEPLOY, ERRORS] };
const OTHER = { claim: "Orders return 502", service: "orders", category: "application",
  role: "symptom", confidence: 0.9, step_id: "logs-orders", evidence: [ERRORS] };
const REPORT = {
  run_id: "r1", status: "succeeded", complete: true, reviewed: true, root_cause: CAUSE,
  findings: [CAUSE, OTHER], steps: [], usage: { tokens: 30000 }, prompts: [],
  alert: { name: "HighErrorRate", service: "orders", summary: "5xx above 5%",
    starts_at: "2026-12-18T12:03:00Z" },
  verified: {
    findings: [CAUSE, OTHER],
    ranking: [{ claim: CAUSE.claim, service: "payments", score: 9.35,
      signals: ["role cause (+4)", "orders depends on payments (+1)"] }],
    rejected_claims: [{ step_id: "s", claim: "The network was down", reason: "no evidence for it" }],
    timeline: [DEPLOY, ERRORS].map((e) => ({ at: e.observed_at, source: e.source,
      summary: e.summary, evidence_id: e.id })),
  },
};
const RUN = { id: "r1", status: "succeeded", steps: [{ id: "code-payments", action: "code_agent",
  status: "succeeded", depends_on: [] }],
  usage: { tokens: 30000, cost_usd: "0.0125", wall_s: 95 },
  budget: { max_tokens: 60000, max_cost_usd: "0.25", max_wall_s: 600 } };

async function page(report = REPORT) {
  const dom = new JSDOM(ui("index.html"), { url: "http://localhost:8800/ui?run=r1", runScripts: "outside-only" });
  const { window } = dom;
  window.fetch = async (url) => ({
    ok: true,
    json: async () => (String(url).endsWith("/report") ? report : RUN),
    text: async () => "# report",
  });
  window.EventSource = class { addEventListener() {} close() {} };
  window.eval(ui("app.js"));
  window.document.dispatchEvent(new window.Event("DOMContentLoaded"));
  await new Promise((resolve) => setTimeout(resolve, 400));  // the 150 ms refresh, then drawing
  return window;
}

test("the page leads with the verified cause, its confidence, why, and its evidence", async () => {
  const { document } = await page();
  const $ = (id) => document.getElementById(id);
  assert.equal($("run").hidden, false);
  assert.equal($("verdict").textContent, "Root cause, verified by the critic");
  assert.equal($("verdict").className, "badge verified");
  assert.equal($("cause").textContent, "A commit broke the fee");
  assert.equal($("cause-meta").textContent, "payments · code change · cause");
  assert.equal($("confidence").value, 0.85);
  assert.equal($("confidence-text").textContent, "85%");
  assert.deepEqual([...$("why").children].map((li) => li.textContent),
    ["role cause (+4)", "orders depends on payments (+1)"]);
  assert.equal($("incident-line").textContent, "HighErrorRate on orders: 5xx above 5%");
  const links = [...$("cause-citations").querySelectorAll("a.cite-link")];
  assert.deepEqual(links.map((a) => [a.textContent, a.getAttribute("href")]),
    [["Evidence 1", "#ev-1"], ["Evidence 2", "#ev-2"]]);
});

test("a citation, clicked or followed with the keyboard, opens and focuses its evidence", async () => {
  const window = await page();
  const { document } = window;
  const link = document.querySelector('#cause-citations a[href="#ev-2"]');
  link.focus();
  assert.equal(document.activeElement, link);  // reachable with Tab: it is a real link
  link.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
  const panel = document.getElementById("ev-2");
  assert.equal(panel.open, true);
  assert.equal(document.activeElement, panel.querySelector("summary"));
  assert.match(panel.querySelector("pre").textContent, /InvalidConfigError\n12:00:59Z GET/);
  assert.match(panel.textContent, /Cited by: A commit broke the fee; Orders return 502/);
});

test("the story marks the deploy, the first symptom and the alert", async () => {
  const { document } = await page();
  const items = [...document.querySelectorAll("#incident-timeline > li")];
  assert.deepEqual(items.map((li) => li.querySelector(".mark")?.textContent ?? ""),
    ["Code change", "First symptom", "Alert fired"]);
  assert.equal(items[0].querySelector("a.cite-link").getAttribute("href"), "#ev-1");
});

test("alternatives, rejections and the budget are shown", async () => {
  const { document } = await page();
  const alternative = document.querySelector("#alternatives > li");
  assert.equal(alternative.querySelector(".claim").textContent, "Orders return 502");
  assert.match(alternative.querySelector(".meta").textContent, /^symptom · orders/);
  assert.match(document.querySelector("#rejected > li").textContent, /no evidence for it/);
  const rows = [...document.querySelectorAll("#budget .meter-row")];
  assert.deepEqual(rows.map((r) => r.querySelector(".meter-text").textContent),
    ["30,000 of 60,000", "$0.0125 of $0.2500", "95 s of 600 s"]);
  assert.equal(rows[0].querySelector("meter").value, 0.5);
});

test("text from the API is never parsed as HTML", async () => {
  const evil = { ...CAUSE, claim: '<img src=x onerror="alert(1)">' };
  const { document } = await page({ ...REPORT, root_cause: evil, findings: [evil] });
  assert.equal(document.getElementById("cause").textContent, evil.claim);
  assert.equal(document.querySelector("img"), null);
});
