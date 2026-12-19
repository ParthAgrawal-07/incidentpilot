// The launch page: the live demo (ADR-0036) and the recorded investigations. Text from the API
// only ever goes in through textContent, never as HTML.
"use strict";

const $ = (id) => document.getElementById(id);
const STAGES = ["warming_up", "breaking", "investigating"];
const POLL_MS = 2500;
const READY_NOTE = "Takes about two to six minutes. Nothing real is harmed.";
let mine = false; // this visitor started, or chose to watch, the demo in progress
let timer = null;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function runUrl(current) {
  return `/run?run=${encodeURIComponent(current.run_id)}&demo=${encodeURIComponent(current.preset)}`;
}

// What the demo box shows for an answer of GET /v1/demo. Touches no DOM, so tests can check it.
function demoView(status, started) {
  const current = status.current;
  if (!current) {
    return { busy: false, stage: null, button: "Break it and investigate", disabled: false,
      note: status.error ? `${status.error} Try again.` : READY_NOTE };
  }
  if (current.stage === "resetting") {
    return { busy: false, stage: null, button: "Putting the shop back", disabled: true,
      note: "The last demo just ended. The shop is ready again in about a minute." };
  }
  if (current.run_id) {
    return { busy: true, stage: current.stage, button: "Watch the investigation", disabled: false,
      note: started ? "Opening the investigation." : "Someone is running a demo right now. You can watch it." };
  }
  return { busy: true, stage: current.stage, button: started ? "Preparing the incident" : "Demo in progress",
    disabled: true, note: started ? "The investigation opens here in about a minute."
      : "Someone just started a demo. You can watch it in a moment." };
}

function pickedService() {
  const input = document.querySelector("input[name=preset]:checked");
  return input ? input.dataset.service : null;
}

function drawMap(stage) {
  const service = pickedService();
  const broken = stage === "breaking" || stage === "investigating";
  $("map").classList.toggle("busy", Boolean(stage));
  for (const node of document.querySelectorAll(".map .node")) {
    const picked = node.dataset.service === service;
    node.classList.toggle("picked", picked && !broken);
    node.classList.toggle("broken", picked && broken);
  }
}

function draw(status) {
  const view = demoView(status, mine);
  if (status.current) {
    const input = document.querySelector(`input[value="${CSS.escape(status.current.preset)}"]`);
    if (input) input.checked = true;
  }
  $("choices").disabled = view.busy;
  $("own-key").hidden = !status.own_key;
  $("start").disabled = view.disabled;
  $("start").textContent = view.button;
  $("demo-note").textContent = view.note;
  $("steps").hidden = !view.busy;
  const at = STAGES.indexOf(view.stage);
  for (const item of $("steps").children) {
    const n = STAGES.indexOf(item.dataset.stage);
    item.className = n < at ? "done" : n === at ? "now" : "";
    if (n === at) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
  }
  drawMap(view.stage);
}

let last = { current: null };

async function poll() {
  clearTimeout(timer);
  try {
    const response = await fetch("/v1/demo", { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    last = await response.json();
    if (mine && last.current && last.current.run_id) {
      window.location.assign(runUrl(last.current));
      return;
    }
    if (!last.current) mine = false;
    draw(last);
  } catch {
    $("start").disabled = true;
    $("demo-note").textContent = "The live demo is offline right now. The recorded investigations below still work.";
  }
  if (!document.hidden) timer = setTimeout(poll, last.current ? POLL_MS : POLL_MS * 6);
}

async function start(submit) {
  submit.preventDefault();
  if (last.current && last.current.run_id) {
    window.location.assign(runUrl(last.current));
    return;
  }
  const preset = new FormData($("demo")).get("preset");
  const key = $("own-key").open ? $("groq-key").value.trim() : "";
  if (key && !/^gsk_[A-Za-z0-9]{20,200}$/.test(key)) {
    $("demo-note").textContent = "That does not look like a Groq key. It starts with gsk_.";
    $("groq-key").focus();
    return;
  }
  $("start").disabled = true;
  try {
    const response = await fetch("/v1/demo/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(key ? { preset, groq_api_key: key } : { preset }),
    });
    if (response.status === 429) {
      $("demo-note").textContent = key
        ? "You have reached today's limit for demos on your own key. Open a recorded investigation below."
        : "Today's free demos are used up. Use your own Groq key, or open a recorded investigation below.";
      if (!key && last.own_key) $("own-key").open = true;
      $("start").disabled = false;
      return;
    }
    if (key && (response.status === 422 || response.status === 503)) {
      $("demo-note").textContent = response.status === 422
        ? "Groq did not accept this key. Check it and try again."
        : "Groq could not check this key. Try again in a moment.";
      $("start").disabled = false;
      return;
    }
    if (!response.ok && response.status !== 409) throw new Error(`HTTP ${response.status}`);
    mine = response.ok;
    if (response.ok) $("groq-key").value = ""; // never kept on the page longer than needed
    if (response.ok) {
      last = await response.json();
      draw(last);
    }
    clearTimeout(timer);
    timer = setTimeout(poll, response.ok ? POLL_MS : 0);
  } catch {
    $("start").disabled = false;
    $("demo-note").textContent = "The demo did not start. Check your connection and try again.";
  }
}

async function examples() {
  const list = $("example-list");
  try {
    const response = await fetch("/examples/index.json");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    for (const example of await response.json()) {
      const item = el("li");
      const what = el("div");
      what.append(el("h3", null, example.title), el("p", "alert", example.alert));
      const finding = el("div");
      const claim = el("p", "finding");
      if (example.finding) claim.append(el("mark", null, example.finding));
      else claim.textContent = "It did not name a root cause.";
      finding.append(claim, el("p", "verdict", example.verdict), el("p", "facts", example.facts));
      const link = el("a", null, "Read the report");
      link.href = `/run?example=${encodeURIComponent(example.id)}&demo=${encodeURIComponent(example.id)}`;
      link.setAttribute("aria-label", `Read the report: ${example.title}`);
      item.append(what, finding, link);
      list.append(item);
    }
  } catch {
    list.append(el("li", null, "The recorded investigations could not load. Reload the page to try again."));
  }
}

function begin() {
  const run = new URLSearchParams(window.location.search).get("run");
  if (run) { // links shared before the launch page existed
    window.location.replace(`/run?run=${encodeURIComponent(run)}`);
    return;
  }
  $("demo").addEventListener("submit", start);
  $("choices").addEventListener("change", () => drawMap(null));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  drawMap(null);
  examples();
  poll();
}

document.addEventListener("DOMContentLoaded", begin);
