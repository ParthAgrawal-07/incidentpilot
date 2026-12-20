// The run page's incident view (IP-35). Run with node --test tests/gui/. The view functions in
// app.js are pure, so they are loaded into a sandbox and checked without a browser or a server.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../../src/incidentpilot/api/ui/app.js", import.meta.url), "utf8");

function load(extra = {}) {
  const context = {
    ...extra,
    document: { addEventListener() {}, getElementById: () => null, ...extra.document },
  };
  runInNewContext(script, context);
  return context;
}

// Values built inside the sandbox come from another realm; compare them as plain JSON.
const plain = (value) => JSON.parse(JSON.stringify(value));

const ev = (id, source, at, summary = id) => ({ id, source, query: `q ${id}`, summary, observed_at: at });
const DEPLOY = ev("commit:abc", "git", "2026-12-18T11:50:00Z", "fee is a fraction now");
const ERRORS = ev("log:1", "loki", "2026-12-18T12:01:00Z", "ERROR InvalidConfigError");
const RATE = ev("metric:1", "prometheus", "2026-12-18T12:02:00Z", "5xx ratio 0.4");
const CAUSE = { claim: "A commit broke the fee", service: "payments", category: "code_change",
  role: "cause", confidence: 0.85, step_id: "code-payments", evidence: [DEPLOY, ERRORS] };
const SYMPTOM = { claim: "Orders return 502", service: "orders", category: "application",
  role: "symptom", confidence: 0.9, step_id: "logs-orders", evidence: [RATE] };
const ALERT = { name: "HighErrorRate", service: "orders", summary: "5xx above 5%",
  starts_at: "2026-12-18T12:03:00Z" };

function reviewedReport() {
  return {
    reviewed: true, complete: true, alert: ALERT, root_cause: CAUSE, findings: [CAUSE, SYMPTOM],
    verified: {
      findings: [CAUSE, SYMPTOM],
      ranking: [
        { claim: CAUSE.claim, service: "payments", score: 9.35,
          signals: ["role cause (+4)", "orders depends on payments (+1)"] },
        { claim: SYMPTOM.claim, service: "orders", score: 2.4, signals: ["role symptom (-2)"] },
      ],
      rejected_claims: [{ step_id: "logs-orders", claim: "The network was down",
        reason: "cites evidence log:404 that is not in the run's evidence store" }],
      timeline: [DEPLOY, ERRORS, RATE].map((e) => ({ at: e.observed_at, source: e.source,
        summary: e.summary, evidence_id: e.id })),
    },
  };
}

test("a verified cause leads with its confidence, the ranking's reasons and its evidence", () => {
  const view = load().headline(reviewedReport());
  assert.equal(view.state, "verified");
  assert.equal(view.label, "Root cause, verified by the critic");
  assert.equal(view.claim, "A commit broke the fee");
  assert.equal(view.meta, "payments · code change · cause");
  assert.equal(view.confidence, 0.85);
  assert.deepEqual(plain(view.why), ["role cause (+4)", "orders depends on payments (+1)"]);
  assert.deepEqual(plain(view.cites), ["commit:abc", "log:1"]);
});

test("the headline says when the cause is preliminary, unknown or still being looked for", () => {
  const { headline } = load();
  const preliminary = headline({ ...reviewedReport(), reviewed: false, complete: false });
  assert.equal(preliminary.state, "preliminary");
  const none = headline({ reviewed: true, complete: true, root_cause: null, findings: [SYMPTOM] });
  assert.equal(none.state, "none");
  assert.equal(none.claim, "Not enough evidence to name a root cause.");
  assert.equal(none.confidence, null);
  assert.equal(headline({ reviewed: false, complete: false, findings: [] }).state, "pending");
});

test("every cited observation is listed once, in time order, with an anchor and its claims", () => {
  const index = load().evidenceIndex(reviewedReport());
  assert.deepEqual([...index.keys()], ["commit:abc", "log:1", "metric:1"]);
  assert.deepEqual([...index.values()].map((e) => e.anchor), ["ev-1", "ev-2", "ev-3"]);
  assert.deepEqual(plain(index.get("log:1").cited_by), ["A commit broke the fee"]);
});

test("the story marks the code change, the first symptom and the alert, in time order", () => {
  const page = load();
  const report = reviewedReport();
  const story = page.incidentTimeline(report, page.evidenceIndex(report));
  assert.deepEqual(plain(story.map((e) => [e.mark, e.source])), [
    ["Code change", "git"], ["First symptom", "loki"], ["", "prometheus"], ["Alert fired", "alert"],
  ]);
  assert.equal(story.at(-1).summary, "HighErrorRate on orders: 5xx above 5%");
});

test("alternatives come with the critic's role and the ranking's reasons; rejections with why", () => {
  const page = load();
  const [alt] = page.alternatives(reviewedReport());
  assert.equal(alt.claim, "Orders return 502");
  assert.equal(alt.role, "symptom");
  assert.equal(alt.score, 2.4);
  assert.deepEqual(plain(alt.signals), ["role symptom (-2)"]);
  assert.equal(page.alternatives(reviewedReport()).length, 1);
  assert.deepEqual(plain(page.rejectedClaims(reviewedReport())), [{ claim: "The network was down",
    reason: "cites evidence log:404 that is not in the run's evidence store" }]);
});

test("spend is shown against the run's budget, and without a limit as a plain number", () => {
  const meters = load().budgetMeters({
    usage: { tokens: 30000, cost_usd: "0.0125", wall_s: 95.4 },
    budget: { max_tokens: 60000, max_cost_usd: "0.25", max_wall_s: null },
  });
  assert.deepEqual(plain(meters.map((m) => [m.label, m.text, m.fraction])), [
    ["Tokens", "30,000 of 60,000", 0.5],
    ["Cost", "$0.0125 of $0.2500", 0.05],
    ["Time", "95 s", null],
  ]);
});

test("a citation opens the observation it cites and moves focus to it", () => {
  let focused = null;
  const summary = { focus() { focused = "summary"; } };
  const panel = { open: false, querySelector: () => summary };
  const page = load({ document: { getElementById: (id) => (id === "ev-2" ? panel : null) } });
  page.openEvidence("ev-2");
  assert.equal(panel.open, true);
  assert.equal(focused, "summary");
  page.openEvidence("ev-404");  // a missing anchor does nothing
});

test("without the network, the page keeps the last loaded run and says it is offline", async () => {
  const nodes = new Map();
  const node = (id) => {
    if (!nodes.has(id)) nodes.set(id, { addEventListener() {}, textContent: "" });
    return nodes.get(id);
  };
  const timers = [];
  const store = new Map();
  let online = true;
  const drawn = [];
  const context = {
    document: { addEventListener() {}, getElementById: node },
    EventSource: class { addEventListener() {} close() {} },
    setTimeout(callback) { timers.push(callback); return 1; },
    sessionStorage: { setItem: (k, v) => store.set(k, v), getItem: (k) => store.get(k) ?? null },
    async fetch(url) {
      if (!online) throw new Error("Failed to fetch");
      return { ok: true, json: () => (url.endsWith("/report") ? { reviewed: true } : { status: "succeeded" }) };
    },
    drawn,
  };
  runInNewContext(script + '\ndrawRun = r => drawn.push(r.status); drawReport = () => {}; follow("r1");', context);
  await timers.shift()();
  assert.deepEqual(plain(drawn), ["succeeded"]);
  assert.ok(store.has("incidentpilot:run:r1"));

  online = false;
  context.follow("r1");  // e.g. a refresh after the network dropped
  await timers.shift()();
  assert.match(node("live").textContent, /^Offline: showing the run as last loaded/);

  const reloaded = { ...context, drawn: [] };  // a reload while offline: draw the saved copy
  runInNewContext(script + '\ndrawRun = r => drawn.push(r.status); drawReport = () => {}; follow("r1");', reloaded);
  await timers.shift()();
  assert.deepEqual(plain(reloaded.drawn), ["succeeded"]);
  assert.match(node("live").textContent, /^Offline: showing the run as last loaded at /);
});

test("a different service can report the same words as the leading finding", () => {
  const report = reviewedReport();
  const other = { ...SYMPTOM, claim: CAUSE.claim };
  report.verified.findings = [CAUSE, other];
  report.verified.ranking[1].claim = CAUSE.claim;
  const [alternative] = load().alternatives(report);
  assert.equal(alternative.score, 2.4);
  assert.match(alternative.meta, /orders/);
});

test("an unreviewed final finding does not promise a future review", () => {
  const report = { ...reviewedReport(), reviewed: false, verified: null };
  assert.equal(load().headline(report).label, "Unreviewed finding");
});
