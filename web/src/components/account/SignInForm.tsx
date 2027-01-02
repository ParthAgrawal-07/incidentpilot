"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { Field } from "@/components/common/Field";
import { callApi } from "@/lib/api";
import { draft, keepDraft } from "@/lib/draft";
import {
  check,
  explain,
  FIELDS,
  STEPS,
  wrongFields,
  type StepName,
  type Typed,
  type Wrong,
} from "@/lib/signin";
import { toast } from "@/lib/toast";

const EMPTY: Typed = { email: "", code: "", password: "" };

/** Where someone goes once signed in. Fixed addresses: a link must not choose it. */
export type After = "/history" | "/investigate";

interface Message {
  text: string;
  bad?: boolean;
}

/** One form for every step. Passwords and codes are sent once and never stored; the address stays in
 *  this tab until someone is signed in. */
export function SignInForm({ first, after = "/history" }: { first: StepName; after?: After }) {
  const router = useRouter();
  const form = useRef<HTMLFormElement>(null);
  const [name, setName] = useState<StepName>(first);
  const [typed, setTyped] = useState<Typed>(EMPTY);
  const [wrong, setWrong] = useState<Wrong>({});
  const [message, setMessage] = useState<Message | null>(null);
  const [busy, setBusy] = useState(false);
  const step = STEPS[name];

  // The code is in the mail app, and a phone may have to load this page again after a look there.
  useEffect(() => {
    const email = draft("email");
    if (email) setTyped((now) => (now.email ? now : { ...now, email }));
  }, []);

  const type = (field: keyof Typed) => (event: { target: { value: string } }) => {
    setTyped({ ...typed, [field]: event.target.value });
    if (field === "email") keepDraft("email", event.target.value.trim());
    if (wrong[field]) setWrong({ ...wrong, [field]: undefined });
  };

  /** Marks the fields and goes to the first one. False when there is nothing to mark. */
  function mark(found: Wrong): boolean {
    setWrong(found);
    const field = FIELDS.find((one) => found[one]);
    if (!field) return false;
    setMessage(null);
    form.current?.querySelector<HTMLInputElement>(`[name=${field}]`)?.focus();
    return true;
  }

  function go(to: StepName, next: Message | null = null) {
    setName(to);
    setTyped({ ...EMPTY, email: typed.email, password: STEPS[to].second ? typed.password : "" });
    setWrong({});
    setMessage(next);
    const plain = to === "signin" || STEPS[to].second;
    const query = new URLSearchParams();
    if (!plain) query.set("step", to);
    if (after === "/investigate") query.set("to", "investigate");
    window.history.replaceState(null, "", query.size ? `/signin?${query}` : "/signin");
  }

  async function resend() {
    const email = typed.email.trim();
    if (mark(check(STEPS.forgot, { ...EMPTY, email }))) return;
    setBusy(true);
    const answer = await callApi("/v1/auth/resend", { email });
    setBusy(false);
    if (answer.ok) toast("If this address still needs confirming, a new code is on its way.");
    else setMessage({ text: explain(answer.problem), bad: true });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const values = { ...typed, email: typed.email.trim(), code: typed.code.trim() };
    if (mark(check(step, values))) return;
    setBusy(true);
    setMessage(null);
    const answer = await callApi(step.path, {
      email: values.email,
      ...(step.code ? { code: values.code } : {}),
      ...(step.password || step.second ? { password: values.password } : {}),
    });
    setBusy(false);
    if (answer.ok && step.next === "history") {
      keepDraft("email", "");
      toast("You are signed in.");
      router.push(after);
      router.refresh();
    } else if (answer.ok && step.next !== "history") {
      go(step.next, step.done ? { text: step.done } : null);
    } else if (answer.problem === "code-needed" && !step.second) {
      go("second");
    } else if (answer.problem === "not-confirmed") {
      go("confirm", { text: "Confirm your email address first.", bad: true });
    } else if (!mark(wrongFields(step, answer.problem, answer.fields))) {
      setMessage({ text: explain(answer.problem), bad: true });
    }
  }

  return (
    <div className="inner">
      <h1>{step.title}</h1>
      {step.hint && <p className="hint">{step.hint}</p>}
      <form ref={form} className="form" noValidate onSubmit={submit}>
        {!step.second && (
          <Field
            label="Email"
            name="email"
            type="email"
            autoComplete="username"
            value={typed.email}
            problem={wrong.email}
            onChange={type("email")}
          />
        )}
        {step.code && (
          <Field
            key={name} // a new field for another code, with nothing left in it
            label={step.codeLabel ?? "Code from the email"}
            autoFocus={step.second}
            name="code"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            value={typed.code}
            problem={wrong.code}
            onChange={type("code")}
          />
        )}
        {step.password && (
          <Field
            label={step.password}
            name="password"
            type="password"
            autoComplete={step.newPassword ? "new-password" : "current-password"}
            hint={step.newPassword ? "At least 10 characters." : undefined}
            value={typed.password}
            problem={wrong.password}
            onChange={type("password")}
          />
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
            disabled={busy}
            onClick={() => (to === "resend" ? void resend() : go(to))}
          >
            {label}
          </button>
        ))}
      </div>
    </div>
  );
}
