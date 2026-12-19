// The investigations of the person who is signed in. Text from the API only ever goes in
// through textContent, never as HTML.
"use strict";

const $ = (id) => document.getElementById(id);

function stateOf(run) {
  if (run.status === "pending" || run.status === "running") return "Investigating";
  if (run.status === "succeeded") return `Took ${Math.round(run.seconds)} seconds`;
  if (run.status === "partial") return "Ended early";
  if (run.status === "failed") return "Failed";
  return run.status.replace("_", " ");
}

function cell(className, text) {
  const node = document.createElement("span");
  node.className = className;
  node.textContent = text;
  return node;
}

function row(run) {
  const item = document.createElement("li");
  const link = document.createElement("a");
  link.href = `/run?run=${encodeURIComponent(run.run_id)}&demo=${encodeURIComponent(run.preset)}`;
  const what = document.createElement("span");
  const title = document.createElement("b");
  title.textContent = run.title;
  const when = document.createElement("time");
  when.className = "when";
  when.dateTime = run.started_at;
  when.textContent = new Date(run.started_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  what.append(title, document.createElement("br"), when);
  const busy = run.status === "pending" || run.status === "running";
  const found = run.finding || (busy ? "Looking for the cause." : "It did not name a root cause.");
  link.append(what, cell("found", found), cell("state", stateOf(run)));
  item.append(link);
  return item;
}

async function load() {
  const answer = await callApi("/v1/account/runs").catch(() => null);
  if (answer?.status === 401) {
    window.location.replace("/signin");
    return;
  }
  if (!answer?.ok) {
    $("state").textContent = "Your history could not load. Reload the page to try again.";
    return;
  }
  const runs = answer.data;
  $("state").textContent = runs.length ? "Newest first. Open one to read its report." : "";
  $("state").hidden = !runs.length;
  $("empty").hidden = runs.length > 0;
  $("runs").replaceChildren(...runs.map(row));
  $("danger").hidden = false;
  if (runs.some((run) => run.status === "pending" || run.status === "running")) setTimeout(load, 5000);
}

async function remove(event) {
  event.preventDefault();
  const button = event.target.querySelector("button");
  button.disabled = true;
  $("delete-say").textContent = "";
  const answer = await callApi("/v1/account/delete", { password: $("delete-password").value }).catch(() => null);
  if (answer?.ok) {
    window.location.replace("/");
    return;
  }
  button.disabled = false;
  $("delete-say").textContent = answer?.status === 401 ? "Wrong password. Nothing was deleted."
    : answer?.status === 429 ? "Too many attempts. Wait 15 minutes. Nothing was deleted."
      : "Your account could not be deleted. Try again in a moment.";
}

document.addEventListener("DOMContentLoaded", () => {
  $("delete").addEventListener("submit", remove);
  load();
});
