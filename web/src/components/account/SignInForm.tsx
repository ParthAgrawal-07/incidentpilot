"use client";

import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";

import { callApi } from "@/lib/api";
import { check, explain, STEPS, type StepName, type Typed } from "@/lib/signin";

const EMPTY: Typed = { email: "", code: "", password: "" };

interface Message {
  text: string;
  bad?: boolean;
}

/** One form for every step. Passwords and codes are sent once and never stored. */
export function SignInForm({ first }: { first: StepName }) {
  const router = useRouter();
  const form = useRef<HTMLFormElement>(null);
  const [name, setName] = useState<StepName>(first);
  const [typed, setTyped] = useState<Typed>(EMPTY);
  const [message, setMessage] = useState<Message | null>(null);
  const [busy, setBusy] = useState(false);
  const step = STEPS[name];

  const type = (field: keyof Typed) => (event: { target: { value: string } }) =>
    setTyped({ ...typed, [field]: event.target.value });

  function focus(field: keyof Typed) {
    form.current?.querySelector<HTMLInputElement>(`[name=${field}]`)?.focus();
  }

  function go(to: StepName, next: Message | null = null) {
    setName(to);
    setTyped({ ...EMPTY, email: typed.email });
    setMessage(next);
    window.history.replaceState(null, "", to === "signin" ? "/signin" : `/signin?step=${to}`);
  }

  async function resend() {
    const email = typed.email.trim();
    const wrong = check(STEPS.forgot, { ...EMPTY, email });
    if (wrong) {
      setMessage({ text: wrong.message, bad: true });
      focus("email");
      return;
    }
    const answer = await callApi("/v1/auth/resend", { email });
    setMessage(
      answer.ok
        ? { text: "If this address still needs confirming, a new code is on its way." }
        : { text: explain(answer.problem), bad: true },
    );
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const values = { ...typed, email: typed.email.trim(), code: typed.code.trim() };
    const wrong = check(step, values);
    if (wrong) {
      setMessage({ text: wrong.message, bad: true });
      focus(wrong.field);
      return;
    }
    setBusy(true);
    setMessage(null);
    const answer = await callApi(step.path, {
      email: values.email,
      ...(step.code ? { code: values.code } : {}),
      ...(step.password ? { password: values.password } : {}),
    });
    setBusy(false);
    if (answer.ok && step.next === "history") {
      router.push("/history");
      router.refresh();
    } else if (answer.ok && step.next !== "history") {
      go(step.next, step.done ? { text: step.done } : null);
    } else if (answer.problem === "not-confirmed") {
      go("confirm", { text: "Confirm your email address first.", bad: true });
    } else {
      setMessage({ text: explain(answer.problem), bad: true });
    }
  }

  return (
    <div className="inner">
      <h1>{step.title}</h1>
      {step.hint && <p className="hint">{step.hint}</p>}
      <form ref={form} className="form" noValidate onSubmit={submit}>
        <label>
          Email
          <input
            name="email"
            type="email"
            autoComplete="username"
            value={typed.email}
            onChange={type("email")}
          />
        </label>
        {step.code && (
          <label>
            Code from the email
            <input
              name="code"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={6}
              value={typed.code}
              onChange={type("code")}
            />
          </label>
        )}
        {step.password && (
          <label>
            {step.password}
            <input
              name="password"
              type="password"
              autoComplete={step.newPassword ? "new-password" : "current-password"}
              value={typed.password}
              onChange={type("password")}
            />
            {step.newPassword && <small>At least 10 characters.</small>}
          </label>
        )}
        <p className={message?.bad ? "say bad" : "say"} role="alert">
          {message?.text}
        </p>
        <button type="submit" disabled={busy}>
          {step.button}
        </button>
      </form>
      <div className="swap">
        {step.links.map(({ to, label }) => (
          <button
            key={label}
            type="button"
            className="link"
            onClick={() => (to === "resend" ? void resend() : go(to))}
          >
            {label}
          </button>
        ))}
      </div>
    </div>
  );
}
