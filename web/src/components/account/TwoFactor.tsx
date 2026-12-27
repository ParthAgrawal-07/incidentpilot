"use client";

import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";

import { Field } from "@/components/common/Field";
import { QrCode } from "@/components/common/QrCode";
import { callApi } from "@/lib/api";
import { BAD_APP_CODE, explain, WRONG_APP_CODE } from "@/lib/signin";
import { toast } from "@/lib/toast";

interface AppKey {
  key: string;
  uri: string;
}

type Wrong = { password?: string; code?: string };

/** Turns the second step of signing in on and off (ADR-0061). */
export function TwoFactor({ on, offered }: { on: boolean; offered: boolean }) {
  const router = useRouter();
  const form = useRef<HTMLFormElement>(null);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [app, setApp] = useState<AppKey | null>(null);
  const [wrong, setWrong] = useState<Wrong>({});
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const asksCode = on || app !== null;

  if (!on && !offered) return null;

  function mark(found: Wrong) {
    setWrong(found);
    const field = found.password ? "password" : "code";
    form.current?.querySelector<HTMLInputElement>(`[name=${field}]`)?.focus();
  }

  function reset() {
    setPassword("");
    setCode("");
    setApp(null);
    setWrong({});
    setProblem("");
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setProblem("");
    const digits = code.trim();
    const missing: Wrong = {
      ...(password ? {} : { password: "Enter your password." }),
      ...(!asksCode || /^\d{6}$/.test(digits) ? {} : { code: BAD_APP_CODE }),
    };
    if (missing.password || missing.code) {
      mark(missing);
      return;
    }
    const step = on ? "stop" : app ? "finish" : "start";
    setBusy(true);
    const answer = await callApi<AppKey>(`/v1/account/two-factor/${step}`, {
      password,
      ...(asksCode ? { code: digits } : {}),
    });
    setBusy(false);
    if (answer.ok && step === "start") {
      setApp(answer.data);
    } else if (answer.ok) {
      reset();
      toast(
        on
          ? "Two-factor sign-in is off. Your password is enough again."
          : "Two-factor sign-in is on. You need a code from your app next time.",
      );
      router.refresh();
    } else if (answer.problem === "wrong-credentials") {
      mark({ password: "Wrong password." });
    } else if (answer.problem === "wrong-code") {
      mark({ code: WRONG_APP_CODE });
    } else {
      setProblem(explain(answer.problem));
    }
  }

  return (
    <details className="second-step">
      <summary>Two-factor sign-in: {on ? "on" : "off"}</summary>
      <p className="lead">
        {on
          ? "Signing in takes your password and a code from your authenticator app. Enter both to turn this off."
          : "Protect your account with a code from an authenticator app on your phone. Someone who learns your password still cannot get in."}
      </p>
      <form ref={form} className="form" noValidate onSubmit={submit}>
        {/* The password stays in the form while the key is shown; the last step needs it again. */}
        {!app && (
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
        )}
        {app && (
          <div className="app-key">
            <QrCode text={app.uri} label="QR code for your authenticator app" />
            <div>
              <p>Scan this with your authenticator app, or type in this key:</p>
              <code>{app.key.match(/.{1,4}/g)?.join(" ")}</code>
              <p>
                <b>Keep the key somewhere safe.</b> If you lose your phone, it sets up a new one. Without
                it you cannot sign in.
              </p>
            </div>
          </div>
        )}
        {asksCode && (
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
          {on ? "Turn off" : app ? "Turn on" : "Set up"}
        </button>
        {app && (
          <button type="button" className="link" onClick={reset}>
            Cancel
          </button>
        )}
      </form>
    </details>
  );
}
