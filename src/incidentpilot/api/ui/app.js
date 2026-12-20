// IncidentPilot run timeline (IP-22). Follows one run over server-sent events and redraws the
// plan, the findings and the fix from the API. Text from the API only ever goes in through
// textContent, never as HTML.
"use strict";

const $ = (id) => document.getElementById(id);


function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

async function getJson(path) {
  const response = await fetch(path, { headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.json();
}

// ---------- the plan as a DAG: one column per level, each step after what it waits for ----------

function levels(steps) {
  const byId = new Map(steps.map((s) => [s.id, s]));
  const depth = new Map();
  const visit = (step, seen) => {
    if (depth.has(step.id)) return depth.get(step.id);
    if (seen.has(step.id)) return 0;
    seen.add(step.id);
    let d = 0;
    for (const dep of step.depends_on || []) {
      const parent = byId.get(dep);
      if (parent) d = Math.max(d, visit(parent, seen) + 1);
    }
    depth.set(step.id, d);
    return d;
  };
  steps.forEach((s) => visit(s, new Set()));
  const columns = [];
  for (const step of steps) {
    const d = depth.get(step.id);
    (columns[d] = columns[d] || []).push(step);
  }
  return columns.filter(Boolean);
}

function drawDag(steps) {
  const dag = $("dag");
  clear(dag);
  for (const column of levels(steps)) {
    const level = el("div", "level");
    for (const step of column) {
      const box = el("div", `step ${step.status}`);
      box.dataset.step = step.id;
      box.append(el("div", "name", step.id));
      const meta = [step.action, step.service, step.status];
      if (step.attempts > 1) meta.push(`${step.attempts} attempts`);
      box.append(el("div", "meta", meta.filter(Boolean).join(" · ")));
      if (step.depends_on && step.depends_on.length) {
        box.append(el("div", "after", `after ${step.depends_on.join(", ")}`));
      }
      if (step.error) box.append(el("div", step.status === "cancelled" ? "after" : "error", step.error));
      level.append(box);
    }
    dag.append(level);
  }
}

// ---------- log lines and metric summaries, in words; the evidence keeps the original text ----------

function logLine(text) {
  // "orders: {json}" as Loki returned it. Long lines are cut, so fall back to picking fields out.
  const start = text.indexOf("{");
  const first = text.slice(start).split("\n")[0];
  let fields;
  try {
    fields = JSON.parse(first);
  } catch {
    const pick = (name) => first.match(new RegExp(`"${name}": ?"((?:[^"\\\\]|\\\\.)*)`))?.[1];
    fields = { service: pick("service"), message: pick("message"), detail: pick("detail"),
      route: pick("route"), query: pick("query") };
  }
  if (!fields || !fields.message) return null;
  const error = typeof fields.error === "string" ? fields.error.trim().split("\n").pop() : "";
  const extra = [fields.detail, error, !fields.detail && fields.route, fields.query,
    fields.status && `status ${fields.status}`,
    (fields.ms || fields.duration_ms) && `${Math.round(fields.ms || fields.duration_ms)} ms`];
  const rest = extra.filter(Boolean).join(", ");
  return `${fields.service ? `${fields.service}: ` : ""}${fields.message}${rest ? ` (${rest})` : ""}`;
}

function metricLine(text) {
  const n = (name) => text.match(new RegExp(`\\b${name} (-?[\\d.]+(?:e[+-]?\\d+)?)`))?.[1];
  const [least, most, mean] = [n("min"), n("max"), n("mean")];
  if (least === undefined || most === undefined) return null;
  const show = (value) => Number(Number(value).toPrecision(3)).toLocaleString("en");
  const last = n("last");
  return `${last === undefined ? "Measured" : `${show(last)} at the end,`} between ${show(least)} and ${show(most)}` +
    (mean === undefined ? "" : `, ${show(mean)} on average`);
}

function readable(source, summary) {
  const text = String(summary || "");
  if (source === "loki") return logLine(text) || text;
  if (source === "prometheus") return metricLine(text) || text;
  return text;
}

// ---------- the incident view: pure functions from the API's JSON to what the page shows ----------
// They touch no DOM, so tests/gui/run_page.test.mjs can check them without a browser.

const SOURCES = { loki: "logs", prometheus: "metrics", git: "code change", code: "code",
  runbooks: "runbook", alertmanager: "alert" };

function evidenceIndex(report) {
  // Every observation any finding cites, once, in time order, with a stable anchor and the
  // claims that cite it.
  const byId = new Map();
  const findings = [...(report.findings || []), ...(report.verified?.findings || [])];
  for (const finding of findings) {
    for (const e of finding.evidence || []) {
      const key = e.id || `${e.source}:${e.query}:${e.summary}`;
      if (!byId.has(key)) byId.set(key, { ...e, key, cited_by: [] });
      const entry = byId.get(key);
      if (!entry.cited_by.includes(finding.claim)) entry.cited_by.push(finding.claim);
    }
  }
  const items = [...byId.values()].sort((a, b) => String(a.observed_at).localeCompare(b.observed_at));
  items.forEach((item, n) => { item.anchor = `ev-${n + 1}`; });
  return new Map(items.map((item) => [item.key, item]));
}

function headline(report) {
  const root = report.root_cause;
  const ranking = report.verified?.ranking || [];
  const why = root ? (ranking.find((r) => r.claim === root.claim)?.signals || []) : [];
  if (root) {
    return {
      state: report.reviewed ? "verified" : "preliminary",
      label: report.reviewed ? "Root cause, verified by the critic"
        : report.complete ? "Unreviewed finding" : "Preliminary: review pending",
      claim: root.claim,
      meta: [root.service, root.category && root.category.replace("_", " "), root.role]
        .filter(Boolean).join(" · "),
      // Calibrated from the evidence once reviewed (ADR-0043); the model's own number before.
      confidence: (report.reviewed ? report.verified?.confidence : null) ?? root.confidence ?? null,
      why,
      cites: (root.evidence || []).map((e) => e.id || `${e.source}:${e.query}:${e.summary}`),
    };
  }
  if (report.reviewed || report.complete) {
    return { state: "none", label: "No root cause named",
      claim: "Not enough evidence to name a root cause.", meta: "", confidence: null, why: [],
      cites: [] };
  }
  return { state: "pending", label: "Investigating", claim: "Looking for the root cause…",
    meta: "", confidence: null, why: [], cites: [] };
}

function drawInShort(report) {
  // The report in plain words (ADR-0045), only once the critic has reviewed it.
  const plain = report.reviewed ? report.verified?.plain : null;
  const box = $("in-short");
  box.hidden = !plain;
  clear(box);
  if (!plain) return;
  const rows = [["What happened", plain.what_happened], ["What to do", plain.what_to_do],
    ["How sure", plain.how_sure], ["Seen before", plain.seen_before]];
  for (const [label, text] of rows) {
    if (!text) continue;
    box.append(el("dt", null, label), el("dd", null, text));
  }
}

function alternatives(report) {
  // The other verified findings, best first, with the critic's role and the ranking's reasons.
  const offset = report.root_cause ? 1 : 0;
  const ranking = report.verified?.ranking || [];
  const findings = report.reviewed ? (report.verified?.findings || []) : (report.findings || []);
  return findings
    .slice(offset)
    .map((f, i) => ({
      claim: f.claim,
      role: f.role || "",
      meta: [f.service, f.category && f.category.replace("_", " ")].filter(Boolean).join(" · "),
      score: ranking[i + offset]?.score ?? null,
      signals: ranking[i + offset]?.signals || [],
      cites: (f.evidence || []).map((e) => e.id || `${e.source}:${e.query}:${e.summary}`),
    }));
}

function rejectedClaims(report) {
  return (report.verified?.rejected_claims || []).map((r) => ({ claim: r.claim, reason: r.reason }));
}

function incidentTimeline(report, index) {
  // The observations in time order, with the code change, the first symptom and the alert
  // marked: the story a responder reads first.
  const entries = report.verified?.timeline?.length
    ? report.verified.timeline.map((t) => ({ at: t.at, source: t.source, summary: t.summary,
      key: t.evidence_id }))
    : [...index.values()].map((e) => ({ at: e.observed_at, source: e.source, summary: e.summary,
      key: e.key }));
  const story = entries.map((e) => ({ ...e, mark: "" }));
  const change = story.filter((e) => e.source === "git").sort(byTime)[0];
  if (change) change.mark = "Code change";
  const relevant = new Set((report.verified?.findings || report.findings || [])
    .filter((f) => f.role === "symptom" &&
      (f.service === report.alert?.service || f.service === report.root_cause?.service))
    .flatMap((f) => (f.evidence || []).map((item) => item.id)));
  for (const item of report.root_cause?.evidence || []) relevant.add(item.id);
  const symptom = story.filter((e) => (e.source === "loki" || e.source === "prometheus")
    && e.key && relevant.has(e.key)).sort(byTime)[0];
  if (symptom) symptom.mark = "First symptom";
  if (report.alert?.starts_at) {
    story.push({ at: report.alert.starts_at, source: "alert", key: null, mark: "Alert fired",
      summary: `${report.alert.name} on ${report.alert.service}` +
        (report.alert.summary ? `: ${report.alert.summary}` : "") });
  }
  return story.sort(byTime);
}

function byTime(a, b) {
  return new Date(a.at) - new Date(b.at);
}

function budgetMeters(run) {
  const usage = run.usage || {};
  const budget = run.budget || {};
  const meter = (label, used, max, show) => ({
    label, used, max: max ?? null, text: show(used) + (max != null ? ` of ${show(max)}` : ""),
    fraction: max ? Math.min(used / max, 1) : null,
  });
  return [
    meter("Tokens", Number(usage.tokens || 0), budget.max_tokens, (n) => Math.round(n).toLocaleString("en")),
    meter("Cost", Number(usage.cost_usd || 0), budget.max_cost_usd != null ? Number(budget.max_cost_usd) : null,
      (n) => `$${n.toFixed(4)}`),
    meter("Time", Number(usage.wall_s || 0), budget.max_wall_s, (n) => `${Math.round(n)} s`),
  ];
}

// ---------- drawing: only textContent, never HTML ----------

function citationLinks(keys, index) {
  const links = [];
  for (const key of keys) {
    const item = index.get(key);
    if (!item) continue;
    const link = el("a", "cite-link", `Evidence ${item.anchor.slice(3)}`);
    link.title = item.id || SOURCES[item.source] || item.source;
    link.href = `#${item.anchor}`;
    link.dataset.anchor = item.anchor;
    links.push(link);
  }
  return links;
}

function openEvidence(anchor) {
  // A citation opens the observation it cites and moves focus to it, for keyboard users too.
  const panel = document.getElementById(anchor);
  if (!panel) return;
  panel.open = true;
  const summary = panel.querySelector("summary");
  (summary || panel).focus();
}

function drawHeadline(report, index) {
  const view = headline(report);
  const verdict = $("verdict");
  verdict.textContent = view.label;
  verdict.className = `badge ${view.state}`;
  $("cause").textContent = view.claim;
  $("cause-meta").textContent = view.meta;
  $("confidence-line").hidden = view.confidence === null;
  if (view.confidence !== null) {
    $("confidence").value = view.confidence;
    $("confidence-text").textContent = `${Math.round(view.confidence * 100)}%`;
  }
  const why = $("why");
  clear(why);
  for (const signal of view.why) why.append(el("li", null, signal));
  const cites = $("cause-citations");
  clear(cites);
  for (const link of citationLinks(view.cites, index)) cites.append(link, document.createTextNode(" "));
  $("guidance").hidden = !report.configuration_guidance;
  $("guidance").textContent = report.configuration_guidance || "";
  drawInShort(report);
  const alert = report.alert;
  $("incident-line").textContent = alert
    ? `${alert.name} on ${alert.service}` + (alert.summary ? `: ${alert.summary}` : "")
    : "";
}

function drawEvidence(index) {
  const list = $("evidence");
  const open = new Set(Array.from(list.querySelectorAll("details[open]"), (d) => d.id));
  clear(list);
  for (const item of index.values()) {
    const entry = el("li");
    const panel = el("details", "evidence");
    panel.id = item.anchor;
    panel.open = open.has(item.anchor);
    const summary = el("summary");
    const when = el("time", null, new Date(item.observed_at).toLocaleTimeString());
    when.dateTime = item.observed_at;
    summary.append(el("span", "source", SOURCES[item.source] || item.source),
      el("span", "what", readable(item.source, item.summary)), when);
    summary.tabIndex = 0;
    panel.append(summary, el("pre", null, item.summary), el("div", "cite", `Query: ${item.query}`));
    if (item.id) panel.append(el("div", "cite", `Id: ${item.id}`));
    panel.append(el("div", "cite", `Cited by: ${item.cited_by.join("; ")}`));
    entry.append(panel);
    list.append(entry);
  }
}

function drawStory(report, index) {
  const list = $("incident-timeline");
  clear(list);
  for (const entry of incidentTimeline(report, index)) {
    const item = el("li", entry.mark ? "marked" : null);
    const time = el("time", null, new Date(entry.at).toLocaleTimeString());
    time.dateTime = entry.at;
    item.append(time);
    if (entry.mark) item.append(el("strong", "mark", entry.mark));
    item.append(el("span", "source", SOURCES[entry.source] || entry.source));
    item.append(el("span", "what", readable(entry.source, entry.summary)));
    for (const link of citationLinks(entry.key ? [entry.key] : [], index)) item.append(link);
    list.append(item);
  }
}

function drawAlternatives(report, index) {
  const list = $("alternatives");
  clear(list);
  const others = alternatives(report);
  if (!others.length) list.append(el("li", "empty", "None."));
  for (const alt of others) {
    const item = el("li");
    item.append(el("div", "claim", alt.claim));
    const meta = [alt.role, alt.meta, alt.score !== null ? `score ${alt.score.toFixed(2)}` : ""];
    item.append(el("div", "meta", meta.filter(Boolean).join(" · ")));
    if (alt.signals.length) item.append(el("div", "signals", alt.signals.join("; ")));
    const cites = el("div", "citations");
    for (const link of citationLinks(alt.cites, index)) cites.append(link, document.createTextNode(" "));
    item.append(cites);
    list.append(item);
  }
  const rejected = $("rejected");
  clear(rejected);
  const gone = rejectedClaims(report);
  if (!gone.length) rejected.append(el("li", "empty", "None."));
  for (const r of gone) {
    const item = el("li");
    item.append(el("div", "claim", r.claim), el("div", "meta", `Critic: ${r.reason}`));
    rejected.append(item);
  }
}

function drawReport(report) {
  $("report-state").textContent = report.reviewed ? "Reviewed by the critic."
    : report.complete ? "Finished without review." : "Preliminary findings. Review pending.";
  const index = evidenceIndex(report);
  drawHeadline(report, index);
  drawStory(report, index);
  drawEvidence(index);
  drawAlternatives(report, index);
}

function drawBudget(run) {
  const box = $("budget");
  clear(box);
  for (const m of budgetMeters(run)) {
    const row = el("div", "meter-row");
    const label = el("span", "meter-label", m.label);
    row.append(label);
    if (m.fraction !== null) {
      const meter = el("meter");
      meter.min = 0;
      meter.max = 1;
      meter.high = 0.8;
      meter.optimum = 0;
      meter.value = m.fraction;
      meter.setAttribute("aria-label", `${m.label} used`);
      row.append(meter);
    }
    row.append(el("span", "meter-text", m.text));
    box.append(row);
  }
}

function drawRun(run) {
  const status = $("status");
  status.textContent = run.status.replace("_", " ");
  status.className = `badge ${run.status}`;
  $("reason").textContent = run.reason || "";
  $("trace").textContent = run.trace_id || "";
  drawBudget(run);
  drawDag(run.steps || []);
  drawFix(run);
}

function drawFix(run) {
  const fix = run.fix;
  const waiting = run.status === "waiting_approval" && fix && fix.proposal;
  $("decision").hidden = !(fix && fix.proposal);
  $("sandbox").hidden = !fix?.sandbox;
  if (fix?.sandbox) {
    $("sandbox-status").textContent = fix.sandbox.passed ? "Sandbox passed" : "Sandbox failed";
    $("sandbox-output").textContent = fix.sandbox.output || "No test output recorded.";
  }
  if (!fix || !fix.proposal) return;
  $("fix-summary").textContent = fix.summary || fix.proposal.rationale || "";
  $("fix-diff").textContent = fix.proposal.diff || "";
  const form = $("decide");
  for (const input of form.querySelectorAll("input, button")) input.disabled = !waiting;
  if (fix.approval) {
    const a = fix.approval;
    $("decide-result").textContent = `${a.decision} by ${a.approver}` +
      (a.change_request ? `: ${a.change_request.url || a.change_request.branch}` : "");
  }
}

// ---------- offline: keep the last loaded run so the page still reads without the network ----------

function remember(runId, run, report) {
  try {
    sessionStorage.setItem(`incidentpilot:run:${runId}`,
      JSON.stringify({ at: new Date().toISOString(), run, report }));
  } catch {
    // storage full or blocked: the page still works, just not after a reload while offline
  }
}

function recall(runId) {
  try {
    const raw = sessionStorage.getItem(`incidentpilot:run:${runId}`);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

// ---------- the live timeline ----------

const DESCRIBE = {
  run_started: (e) => (e.resumed ? "Run resumed by a worker" : "Run started"),
  step_started: (e) => `${e.step_id} started (attempt ${e.attempt})`,
  step_finished: (e) => `${e.step_id} finished` + (e.reused ? " (from checkpoint)" : ""),
  step_retrying: (e) => `${e.step_id} failed attempt ${e.attempt}, retrying: ${e.error}`,
  step_failed: (e) => `${e.step_id} failed: ${e.error}`,
  step_skipped: (e) => `${e.step_id} skipped: ${e.reason}`,
  tool_called: (e) => `${e.step_id} called ${e.tool}: ` +
    (e.error ? `error ${e.error}` : `${e.items} items${e.truncated ? ", cut" : ""}`),
  claim_dropped: (e) => `${e.step_id} dropped a claim: ${e.reason}`,
  steps_added: (e) => `${e.step_id} added ${e.added.join(", ")}`,
  claim_rejected: (e) => `Critic rejected a claim: ${e.reason}`,
  approval_requested: (e) => `${e.step_id} proposed a tested fix; waiting for a decision`,
  fix_decided: (e) => `Fix ${e.decision}; run ${e.status.replace("_", " ")}`,
  run_finished: (e) => `Run ${e.status.replace("_", " ")}` + (e.reason ? `: ${e.reason}` : ""),
};

function addToTimeline(event) {
  const describe = DESCRIBE[event.kind] || ((e) => e.kind);
  const item = el("li");
  const when = new Date(event.at);
  const time = el("time", null, when.toLocaleTimeString());
  time.dateTime = event.at;
  item.append(time, document.createTextNode(describe(event)));
  $("timeline").prepend(item);
}

// ---------- the public demo (ADR-0036): the real cause, and recorded investigations ----------

async function showAnswer(slug) {
  // Only after the run has ended, so the reader can compare it with the report.
  if (!slug) return;
  try {
    const answer = (await getJson("/examples/answers.json"))[slug];
    if (!answer) return;
    $("answer-text").textContent = answer;
    $("answer").hidden = false;
  } catch {
    // Not the public site: there is no recorded answer to show.
  }
}

async function showExample(slug, demo) {
  $("run").hidden = false;
  try {
    const saved = await getJson(`/examples/${encodeURIComponent(slug)}.json`);
    drawRun(saved.run);
    drawReport(saved.report);
    $("report-md").textContent = saved.markdown;
    $("timeline").hidden = $("events-title").hidden = true;
    $("live").textContent = `Recorded on ${new Date(saved.run.created_at).toLocaleDateString()}`;
    await showAnswer(demo);
  } catch (error) {
    $("live").textContent = `Could not load this recording. ${error.message}`;
  }
}

// ---------- wiring ----------

function follow(runId, demo) {
  const base = `/v1/runs/${encodeURIComponent(runId)}`;
  let pending = null;
  let revision = 0;
  let markdownRevision = 0;
  let drawn = false; // something is on the page, so a failed refresh keeps it
  const loadMarkdown = async () => {
    const request = ++markdownRevision;
    if (!$("markdown").open) return;
    try {
      const response = await fetch(base + "/report.md");
      if (!response.ok) throw new Error("HTTP " + response.status);
      const body = await response.text();
      if (request === markdownRevision) $("report-md").textContent = body;
    } catch (error) {
      if (request === markdownRevision) $("report-md").textContent = error.message;
    }
  };
  $("markdown").addEventListener("toggle", loadMarkdown);
  const refresh = () => {
    if (pending) return;
    const request = ++revision;
    pending = setTimeout(async () => {
      pending = null;
      try {
        const [run, report] = await Promise.all([getJson(base), getJson(base + "/report")]);
        if (request !== revision) return;
        drawRun(run);
        drawReport(report);
        drawn = true;
        remember(runId, run, report);
        await loadMarkdown();
      } catch (error) {
        if (request !== revision) return;
        const saved = drawn ? null : recall(runId);
        if (saved) {
          drawRun(saved.run);
          drawReport(saved.report);
          drawn = true;
        }
        $("live").textContent = drawn
          ? `Offline: showing the run as last loaded${saved ? ` at ${new Date(saved.at).toLocaleTimeString()}` : ""}. ${error.message}`
          : "Could not load run. " + error.message;
      }
    }, 150);
  };

  $("run").hidden = false;
  refresh();
  const source = new EventSource(`${base}/events`);
  source.onopen = () => { $("live").textContent = "Live"; };
  source.onerror = () => {
    if (source.readyState === EventSource.CLOSED) $("live").textContent = "stopped";
    else $("live").textContent = "reconnecting";
  };
  for (const kind of Object.keys(DESCRIBE)) {
    source.addEventListener(kind, (message) => {
      addToTimeline(JSON.parse(message.data));
      refresh();
    });
  }
  source.addEventListener("end", (message) => {
    const { status } = JSON.parse(message.data);
    $("live").textContent = `run ended (${status.replace("_", " ")})`;
    source.close();
    refresh();
    showAnswer(demo);
  });

  $("decide").addEventListener("submit", async (submit) => {
    submit.preventDefault();
    const action = submit.submitter ? submit.submitter.value : "reject";
    const result = $("decide-result");
    result.textContent = `sending ${action}…`;
    const token = $("token").value;
    $("token").value = "";
    try {
      const response = await fetch(base + "/" + action, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
        body: JSON.stringify({
          approver: $("approver").value || null,
          comment: $("comment").value || null,
        }),
      });
      if (response.ok) {
        result.textContent = action === "approve" ? "Approved." : "Rejected.";
      } else {
        const problem = await response.json().catch(() => ({}));
        result.textContent = problem.detail || problem.title || "HTTP " + response.status;
      }
    } catch {
      result.textContent = "Connection interrupted. Check the run before retrying.";
    }
    refresh();
  });
}

function followCitations(root) {
  root.addEventListener("click", (click) => {
    const link = click.target.closest && click.target.closest("a.cite-link");
    if (link) openEvidence(link.dataset.anchor);
  });
}

function start() {
  followCitations(document.body);
  window.addEventListener("offline", () => {
    $("live").textContent = "Offline: showing the run as last loaded.";
  });
  const query = new URLSearchParams(window.location.search);
  const runId = query.get("run");
  if (runId) {
    $("run-id").value = runId;
    follow(runId, query.get("demo"));
  } else if (query.get("example")) {
    showExample(query.get("example"), query.get("demo"));
  }
}

document.addEventListener("DOMContentLoaded", start);
