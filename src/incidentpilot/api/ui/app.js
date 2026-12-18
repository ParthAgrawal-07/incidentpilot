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
      if (step.error) box.append(el("div", "error", step.error));
      level.append(box);
    }
    dag.append(level);
  }
}

// ---------- run, report and fix ----------

function drawRun(run) {
  $("title").textContent = `Run ${run.id}`;
  const status = $("status");
  status.textContent = run.status.replace("_", " ");
  status.className = `badge ${run.status}`;
  $("reason").textContent = run.reason || "";
  $("trace").textContent = run.trace_id || "";
  const usage = run.usage || {};
  const parts = [];
  if (usage.tokens !== undefined) {
    const tokens = [usage.tokens, run.budget?.max_tokens].filter(n => n != null);
    parts.push(tokens.join(" / ") + " tokens");
  }
  if (usage.cost_usd !== undefined) parts.push(`$${Number(usage.cost_usd).toFixed(4)}`);
  if (usage.wall_s !== undefined) parts.push(`${Math.round(usage.wall_s)} s`);
  $("usage").textContent = parts.join(", ");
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

function claimLine(finding) {
  const item = el("li");
  item.append(el("div", "claim", finding.claim));
  const confidence = Math.round((finding.confidence || 0) * 100);
  const meta = [finding.role, finding.service, finding.category, finding.step_id,
    "Model confidence " + confidence + "%"];
  item.append(el("div", "cite", meta.filter(Boolean).join(" · ")));
  for (const e of finding.evidence || []) {
    const panel = el("details", "evidence");
    panel.dataset.id = e.id || "";
    panel.append(el("summary", null, [e.id, e.source, e.observed_at].filter(Boolean).join(" · ")));
    panel.append(el("pre", null, e.summary), el("div", "cite", e.query));
    item.append(panel);
  }
  return item;
}

function drawReport(report) {
  $("report-state").textContent = report.reviewed ? "Reviewed by the critic."
    : report.complete ? "Finished without review." : "Preliminary findings. Review pending.";
  const rejected = report.verified?.rejected_claims || [];
  $("rejections").hidden = !rejected.length;
  clear($("rejected"));
  for (const entry of rejected) {
    $("rejected").append(el("li", null, entry.claim + " — " + entry.reason));
  }
  const root = $("root-cause");
  clear(root);
  if (report.root_cause) {
    const box = el("div", "root");
    box.append(el("strong", null, report.reviewed ? "Root cause · " : "Hypothesis · "));
    box.append(document.createTextNode(report.root_cause.claim));
    root.append(box);
  } else if (report.reviewed || report.complete) {
    root.append(el("p", "waiting_approval", "Insufficient evidence to identify a root cause."));
  }
  if (report.configuration_guidance) {
    root.append(el("p", null, report.configuration_guidance));
  }
  const list = $("findings");
  const expanded = new Set(Array.from(list.querySelectorAll("details[open]"), d => d.dataset.id));
  clear(list);
  for (const finding of report.findings || []) list.append(claimLine(finding));
  for (const panel of list.querySelectorAll("details")) panel.open = expanded.has(panel.dataset.id);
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

// ---------- wiring ----------

function follow(runId) {
  const base = `/v1/runs/${encodeURIComponent(runId)}`;
  let pending = null;
  let revision = 0;
  let markdownRevision = 0;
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
        await loadMarkdown();
      } catch (error) {
        if (request === revision) $("live").textContent = "Could not load run. " + error.message;
      }
    }, 150);
  };

  $("run").hidden = false;
  refresh();
  const source = new EventSource(`${base}/events`);
  source.onopen = () => { $("live").textContent = "following"; };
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
          approver: $("approver").value,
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

function start() {
  const runId = new URLSearchParams(window.location.search).get("run");
  if (runId) {
    $("run-id").value = runId;
    follow(runId);
  }
}

document.addEventListener("DOMContentLoaded", start);
