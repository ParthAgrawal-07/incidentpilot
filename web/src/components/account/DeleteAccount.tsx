"use client";

import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";

import { Field } from "@/components/common/Field";
import { callApi } from "@/lib/api";
import { toast } from "@/lib/toast";

function reason(status: number): string {
  if (status === 429) return "Too many attempts. Wait 15 minutes. Nothing was deleted.";
  return "Your account could not be deleted. Try again in a moment.";
}

export function DeleteAccount() {
  const router = useRouter();
  const form = useRef<HTMLFormElement>(null);
  const [password, setPassword] = useState("");
  const [wrong, setWrong] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  function mark(text: string) {
    setWrong(text);
    form.current?.querySelector("input")?.focus();
  }

  async function remove(event: FormEvent) {
    event.preventDefault();
    setProblem("");
    if (!password) {
      mark("Enter your password. Nothing was deleted.");
      return;
    }
    setBusy(true);
    const answer = await callApi("/v1/account/delete", { password });
    if (answer.ok) {
      toast("Your account and everything in it are deleted.");
      router.push("/");
      router.refresh();
      return;
    }
    setBusy(false);
    if (answer.problem === "wrong-credentials") mark("Wrong password. Nothing was deleted.");
    else setProblem(reason(answer.status));
  }

  return (
    <details className="danger">
      <summary>Delete account</summary>
      <p className="lead">
        This deletes your account, your history and the reports in it. Links you shared stop working.
        It cannot be undone. Backup copies are gone within 15 days.
      </p>
      <form ref={form} className="form" noValidate onSubmit={remove}>
        <Field
          label="Your password"
          name="password"
          type="password"
          autoComplete="current-password"
          value={password}
          problem={wrong}
          onChange={(event) => {
            setPassword(event.target.value);
            setWrong("");
          }}
        />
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
