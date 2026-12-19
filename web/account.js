// Who is signed in, on every page of the site. The session is a cookie that scripts cannot read,
// so the page asks the server. Nothing about the person is kept in the browser.
"use strict";

async function callApi(path, body) {
  const response = await fetch(path, body === undefined
    ? { headers: { Accept: "application/json" }, cache: "no-store" }
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  return { ok: response.ok, status: response.status, data };
}

const whoIsIt = callApi("/v1/account")
  .then((answer) => (answer.ok ? answer.data : null))
  .catch(() => null);

async function drawWho() {
  const person = await whoIsIt;
  const box = document.getElementById("who");
  if (!person || !box) return;
  const history = document.createElement("a");
  history.href = "/history";
  history.textContent = "Your investigations";
  const out = document.createElement("button");
  out.type = "button";
  out.className = "link";
  out.textContent = "Sign out";
  out.title = person.email;
  out.addEventListener("click", async () => {
    out.disabled = true;
    const answer = await callApi("/v1/auth/logout", {}).catch(() => ({ ok: false }));
    if (answer.ok) window.location.assign("/");
    else {
      out.disabled = false;
      out.textContent = "Could not sign out. Try again";
    }
  });
  box.replaceChildren(history, out);
  for (const link of document.querySelectorAll('main a[href="/signin#signup"]')) {
    link.href = "/history";
    link.textContent = "Open your investigations";
  }
}

document.addEventListener("DOMContentLoaded", drawWho);
