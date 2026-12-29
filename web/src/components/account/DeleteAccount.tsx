"use client";

import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";

import { Field } from "@/components/common/Field";
import { callApi } from "@/lib/api";
import { forgetOlder } from "@/lib/olderRuns";
import { BAD_APP_CODE, WRONG_APP_CODE } from "@/lib/signin";
import { toast } from "@/lib/toast";

function reason(status: number): string {
  if (status === 429) return "Too many attempts. Wait 15 minutes. Nothing was deleted.";
  return "Your account could not be deleted. Try again in a moment.";
}

export function DeleteAccount({ twoFactor = false }: { twoFactor?: boolean }) {
  const router = useRouter();
  const form = useRef<HTMLFormElement>(null);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [wrong, setWrong] = useState<{ password?: string; code?: string }>({});
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  function mark(field: "password" | "code", text: string) {
    setWrong({ [field]: `${text} Nothing was deleted.` });
    form.current?.querySelector<HTMLInputElement>(`[name=${field}]`)?.focus();
  }

  async function remove(event: FormEvent) {
    event.preventDefault();
    setProblem("");
    if (!password) {
      mark("password", "Enter your password.");
      return;
    }
    if (twoFactor && !/^\d{6}$/.test(code.trim())) {
      mark("code", BAD_APP_CODE);
      return;
    }
    setBusy(true);
    const answer = await callApi("/v1/account/delete", {
      password,
      ...(twoFactor ? { code: code.trim() } : {}),
    });
    if (answer.ok) {
      forgetOlder();
      toast("Your account and everything in it are deleted.");
      router.push("/");
      router.refresh();
      return;
    }
    setBusy(false);
    if (answer.problem === "wrong-credentials") mark("password", "Wrong password.");
    else if (answer.problem === "wrong-code") mark("code", WRONG_APP_CODE);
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
          problem={wrong.password}
          onChange={(event) => {
            setPassword(event.target.value);
            setWrong({});
          }}
        />
        {twoFactor && (
          <Field
            label="Code from your app"
            name="code"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            value={code}
            problem={wrong.code}
            onChange={(event) => {
              setCode(event.target.value);
              setWrong({});
            }}
          />
        )}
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
