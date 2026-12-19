// The sign-in and history pages in a real DOM (jsdom, see run_page_dom.test.mjs), ADR-0038.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(new URL("../../tools/mermaid-check/package.json", import.meta.url));
const { JSDOM, VirtualConsole } = require("jsdom");
const web = (name) => readFileSync(new URL(`../../web/${name}`, import.meta.url), "utf8");
const wait = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));
const problem = (status, kind) => ({ status, body: { type: `urn:incidentpilot:problem:${kind}` } });

async function open(name, answers, hash = "") {
  // jsdom reports page changes as "not implemented" instead of doing them: that is the signal.
  const left = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on("jsdomError", (error) => left.push(error.message));
  const { window } = new JSDOM(web(`${name}.html`), { url: `https://site.test/${name}${hash}`,
    runScripts: "outside-only", virtualConsole });
  const sent = [];
  window.fetch = async (path, options = {}) => {
    if (options.method === "POST") sent.push([path, JSON.parse(options.body)]);
    const { status = 200, body = null } = answers[path] ?? problem(401, "signed-out");
    return { ok: status < 400, status, json: async () => body };
  };
  window.eval(`${web("account.js")}\n${web(`${name}.js`)}`);
  window.document.dispatchEvent(new window.Event("DOMContentLoaded"));
  await wait();
  const $ = (id) => window.document.getElementById(id);
  const submit = async (id = "form") => {
    $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
    await wait();
  };
  return { window, $, sent, submit, left };
}

test("creating an account leads to the code, then to signing in", async () => {
  const ok = { "/v1/auth/signup": { status: 202 }, "/v1/auth/confirm": { status: 204 } };
  const { window, $, sent, submit } = await open("signin", ok, "#signup");
  assert.equal($("title").textContent, "Create account");
  $("email").value = "ada@example.org";
  $("password").value = "too short";
  await submit();
  assert.match($("say").textContent, /at least 10 characters/);
  assert.equal(sent.length, 0);
  $("password").value = "long enough now";
  await submit();
  assert.equal($("title").textContent, "Check your email");
  assert.equal($("password").value, "");
  $("code").value = "123456";
  await submit();
  assert.equal($("title").textContent, "Sign in");
  assert.match($("say").textContent, /Email confirmed/);
  assert.deepEqual(sent, [
    ["/v1/auth/signup", { email: "ada@example.org", password: "long enough now" }],
    ["/v1/auth/confirm", { email: "ada@example.org", code: "123456" }],
  ]);
  assert.equal(window.localStorage.length + window.sessionStorage.length, 0);
});

test("a wrong password is explained, and an unconfirmed address goes to the code", async () => {
  const answers = { "/v1/auth/login": problem(401, "wrong-credentials") };
  const { $, submit } = await open("signin", answers);
  $("email").value = "ada@example.org";
  $("password").value = "guess";
  await submit();
  assert.equal($("say").textContent, "Wrong email or password.");
  assert.equal($("submit").disabled, false);
  answers["/v1/auth/login"] = problem(403, "not-confirmed");
  await submit();
  assert.equal($("title").textContent, "Check your email");
});

test("the history lists runs as text, and deleting asks for the password", async () => {
  const run = { run_id: "r1", preset: "charges-fail", title: "Charges are failing",
    started_at: "2026-12-19T12:00:00Z", status: "succeeded", finding: "<b>cause</b>", seconds: 41.6 };
  const { window, $, sent, submit } = await open("history", {
    "/v1/account": { body: { email: "ada@example.org" } },
    "/v1/account/runs": { body: [run, { ...run, run_id: "r2", finding: null, status: "partial" }] },
    "/v1/account/delete": problem(401, "wrong-credentials"),
  });
  const rows = [...$("runs").querySelectorAll("a")];
  assert.equal(rows[0].getAttribute("href"), "/run?run=r1&demo=charges-fail");
  assert.equal(rows[0].querySelector(".found").textContent, "<b>cause</b>");
  assert.equal(rows[0].querySelector(".state").textContent, "Took 42 seconds");
  assert.match(rows[1].textContent, /did not name a root cause.*Ended early/);
  assert.equal($("empty").hidden, true);
  assert.match($("who").textContent, /Your investigations.*Sign out/);
  $("delete-password").value = "nope";
  await submit("delete");
  assert.deepEqual(sent, [["/v1/account/delete", { password: "nope" }]]);
  assert.match($("delete-say").textContent, /Nothing was deleted/);
  window.close();
});

test("an empty history invites a demo, and a signed-out visitor is sent to sign in", async () => {
  const empty = await open("history", { "/v1/account": { body: { email: "a@b.co" } },
    "/v1/account/runs": { body: [] } });
  assert.equal(empty.$("empty").hidden, false);
  assert.equal(empty.left.length, 0);
  const out = await open("history", {});
  assert.equal(out.$("danger").hidden, true);
  assert.match(out.left.join(), /navigation/);
});
