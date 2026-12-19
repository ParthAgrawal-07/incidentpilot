// Sign in, create an account, confirm the email address, reset a password: one form, five steps.
// Passwords and codes go to the server once and are never stored.
"use strict";

const $ = (id) => document.getElementById(id);

const STEPS = {
  signin: { title: "Sign in", button: "Sign in", path: "/v1/auth/login", password: "Password",
    autocomplete: "current-password", hint: "", links: [["signup", "Create account"], ["forgot", "Forgot password?"]] },
  signup: { title: "Create account", button: "Create account", path: "/v1/auth/signup",
    password: "Choose a password", autocomplete: "new-password", next: "confirm",
    hint: "Keep the investigations you start. It is free.", links: [["signin", "I have an account"]] },
  confirm: { title: "Check your email", button: "Confirm email", path: "/v1/auth/confirm", code: true,
    next: "signin", hint: "If this address is new here, we sent it a 6-digit code. It can take a minute, so check your spam folder too.",
    done: "Email confirmed. Sign in to continue.", links: [["resend", "Send a new code"], ["signin", "I have an account"]] },
  forgot: { title: "Reset your password", button: "Email me a code", path: "/v1/auth/forgot", next: "reset",
    hint: "Enter the email address of your account.", links: [["signin", "Back to sign in"]] },
  reset: { title: "Choose a new password", button: "Save new password", path: "/v1/auth/reset", code: true,
    password: "New password", autocomplete: "new-password", next: "signin",
    hint: "If this address has an account, we sent it a 6-digit code.",
    done: "Password changed. Sign in with the new one.", links: [["forgot", "Send a new code"], ["signin", "Back to sign in"]] },
};

const PROBLEMS = {
  "wrong-credentials": "Wrong email or password.",
  "wrong-code": "This code is wrong or too old. Check it, or send a new one.",
  "weak-password": "This password is too easy to guess. Choose a different one.",
  "too-many-attempts": "Too many attempts. Wait 15 minutes, then try again.",
  "accounts-disabled": "Accounts are not available on this server.",
};

let step = "signin";

function say(text, bad = false) {
  $("say").textContent = text;
  $("say").className = bad ? "say bad" : "say";
}

// The first thing wrong with what was typed, as [field id, message], or null.
function check(current, values) {
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(values.email)) return ["email", "Enter your email address, like ada@example.org."];
  if (current.code && !/^\d{6}$/.test(values.code)) return ["code", "Enter the 6 digits from the email."];
  if (current.password && !values.password) return ["password", "Enter your password."];
  if (current.autocomplete === "new-password" && values.password.length < 10) {
    return ["password", "Use at least 10 characters for the password."];
  }
  return null;
}

function show(name, message = "") {
  step = name;
  const current = STEPS[name];
  $("title").textContent = current.title;
  document.title = `${current.title}, IncidentPilot`;
  $("hint").textContent = current.hint;
  $("submit").textContent = current.button;
  $("code-row").hidden = !current.code;
  $("code").value = "";
  $("password-row").hidden = !current.password;
  $("password").value = "";
  if (current.password) {
    $("password-name").textContent = current.password;
    $("password").autocomplete = current.autocomplete;
    $("password-help").hidden = current.autocomplete !== "new-password";
  }
  $("swap").replaceChildren(...current.links.map(([target, label]) => {
    const link = document.createElement("button");
    link.type = "button";
    link.className = "link";
    link.textContent = label;
    link.addEventListener("click", () => (target === "resend" ? resend() : go(target)));
    return link;
  }));
  say(message);
  (($("email").value && current.code && $("code")) || ($("email").value && current.password && $("password")) || $("email")).focus();
}

function go(name, message) {
  window.history.replaceState(null, "", name === "signin" ? "/signin" : `/signin#${name}`);
  show(name, message);
}

async function resend() {
  const email = $("email").value.trim();
  const wrong = check({}, { email });
  if (wrong) {
    say(wrong[1], true);
    $("email").focus();
    return;
  }
  const answer = await callApi("/v1/auth/resend", { email }).catch(() => null);
  if (answer?.ok) say("If this address still needs confirming, a new code is on its way.");
  else say(problem(answer), true);
}

function problem(answer) {
  if (!answer) return "No connection. Check your network and try again.";
  const kind = String(answer.data?.type || "").split(":").pop();
  return PROBLEMS[kind] || "That did not work. Try again in a moment.";
}

async function submit(event) {
  event.preventDefault();
  const current = STEPS[step];
  const values = { email: $("email").value.trim(), code: $("code").value.trim(), password: $("password").value };
  const wrong = check(current, values);
  if (wrong) {
    say(wrong[1], true);
    $(wrong[0]).focus();
    return;
  }
  const body = { email: values.email };
  if (current.code) body.code = values.code;
  if (current.password) body.password = values.password;
  $("submit").disabled = true;
  say("");
  const answer = await callApi(current.path, body).catch(() => null);
  $("submit").disabled = false;
  if (answer?.ok) {
    if (step === "signin") window.location.assign("/history");
    else go(current.next, current.done);
  } else if (answer?.status === 403) {
    go("confirm", "Confirm your email address first.");
  } else {
    say(problem(answer), true);
  }
}

function begin() {
  $("form").addEventListener("submit", submit);
  const fromLink = () => show(STEPS[window.location.hash.slice(1)] ? window.location.hash.slice(1) : "signin");
  window.addEventListener("hashchange", fromLink);
  fromLink();
  whoIsIt.then((person) => { if (person) window.location.replace("/history"); });
}

document.addEventListener("DOMContentLoaded", begin);
