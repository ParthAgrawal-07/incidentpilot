"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { callApi } from "@/lib/api";

function reason(status: number): string {
  if (status === 401) return "Wrong password. Nothing was deleted.";
  if (status === 429) return "Too many attempts. Wait 15 minutes. Nothing was deleted.";
  return "Your account could not be deleted. Try again in a moment.";
}

export function DeleteAccount() {
  const router = useRouter();
  const [password, setPassword] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  async function remove(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setProblem("");
    const answer = await callApi("/v1/account/delete", { password });
    if (answer.ok) {
      router.push("/");
      router.refresh();
      return;
    }
    setBusy(false);
    setProblem(reason(answer.status));
  }

  return (
    <details className="danger">
      <summary>Delete account</summary>
      <p className="lead">
        This deletes your account, your history and the reports in it. Links you shared stop working.
        It cannot be undone. Backup copies are gone within 15 days.
      </p>
      <form className="form" onSubmit={remove}>
        <label>
          Your password
          <input
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        </label>
        <p className="say bad" role="alert">
          {problem}
        </p>
        <button type="submit" disabled={busy}>
          Delete my account
        </button>
      </form>
    </details>
  );
}
