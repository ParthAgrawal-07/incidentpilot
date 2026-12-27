/** The steps of signing in, creating an account and resetting a password. */

export type StepName = "signin" | "signup" | "confirm" | "forgot" | "reset" | "second";

export interface Step {
  title: string;
  button: string;
  path: string;
  hint: string;
  /** Label of the password field; absent when the step has none. */
  password?: string;
  newPassword?: boolean;
  code?: boolean;
  /** What the code field is called; the code from the email when absent. */
  codeLabel?: string;
  /** The second half of signing in: the email address and password were given just before. */
  second?: boolean;
  next: StepName | "history";
  /** Said on the next step. */
  done?: string;
  links: { to: StepName | "resend"; label: string }[];
}

const BACK = { to: "signin", label: "Back to sign in" } as const;
const HAVE_ACCOUNT = { to: "signin", label: "I have an account" } as const;

export const STEPS: Record<StepName, Step> = {
  signin: {
    title: "Sign in",
    button: "Sign in",
    path: "/v1/auth/login",
    hint: "",
    password: "Password",
    next: "history",
    links: [
      { to: "signup", label: "Create account" },
      { to: "forgot", label: "Forgot password?" },
    ],
  },
  second: {
    title: "Enter your code",
    button: "Sign in",
    path: "/v1/auth/login",
    hint: "Your account is protected by a second step. Open your authenticator app and enter the 6 digits it shows for IncidentPilot.",
    code: true,
    codeLabel: "Code from your app",
    second: true,
    next: "history",
    links: [BACK],
  },
  signup: {
    title: "Create account",
    button: "Create account",
    path: "/v1/auth/signup",
    hint: "Keep the investigations you start. It is free.",
    password: "Choose a password",
    newPassword: true,
    next: "confirm",
    links: [HAVE_ACCOUNT],
  },
  confirm: {
    title: "Check your email",
    button: "Confirm email",
    path: "/v1/auth/confirm",
    hint: "If this address is new here, we sent it a 6-digit code. It can take a minute, so check your spam folder too.",
    code: true,
    next: "signin",
    done: "Email confirmed. Sign in to continue.",
    links: [{ to: "resend", label: "Send a new code" }, HAVE_ACCOUNT],
  },
  forgot: {
    title: "Reset your password",
    button: "Email me a code",
    path: "/v1/auth/forgot",
    hint: "Enter the email address of your account.",
    next: "reset",
    links: [BACK],
  },
  reset: {
    title: "Choose a new password",
    button: "Save new password",
    path: "/v1/auth/reset",
    hint: "If this address has an account, we sent it a 6-digit code.",
    password: "New password",
    newPassword: true,
    code: true,
    next: "signin",
    done: "Password changed. Sign in with the new one.",
    links: [{ to: "forgot", label: "Send a new code" }, BACK],
  },
};

export function stepNamed(name: string | undefined): StepName {
  const known = name !== undefined && Object.hasOwn(STEPS, name);
  // The second half has nothing to work with without the first.
  return known && !STEPS[name as StepName].second ? (name as StepName) : "signin";
}

const PROBLEMS: ReadonlyMap<string, string> = new Map([
  ["wrong-credentials", "Wrong email or password."],
  ["wrong-code", "This code is wrong or too old. Check it, or send a new one."],
  ["weak-password", "This password is too easy to guess. Choose a different one."],
  ["too-many-attempts", "Too many attempts. Wait 15 minutes, then try again."],
  ["sign-up-paused", "New accounts are paused for now. You can still run a demo without one."],
  ["accounts-disabled", "Accounts are not available on this server."],
  ["offline", "No connection. Check your network and try again."],
]);

export const explain = (problem: string): string =>
  PROBLEMS.get(problem) ?? "That did not work. Try again in a moment.";

export interface Typed {
  email: string;
  code: string;
  password: string;
}

/** What is wrong with each field; nothing for the fields that are fine. */
export type Wrong = Partial<Record<keyof Typed, string>>;

export const FIELDS = ["email", "code", "password"] as const satisfies readonly (keyof Typed)[];

const BAD_EMAIL = "Enter your email address, like ada@example.org.";
const BAD_CODE = "Enter the 6 digits from the email.";
export const BAD_APP_CODE = "Enter the 6 digits from your authenticator app.";
export const WRONG_APP_CODE = "This code is wrong or was used already. Wait for the next one.";
const SHORT_PASSWORD = "Use at least 10 characters for the password.";

/** Everything wrong with what was typed, so that people can fix it all in one go. */
export function check(step: Step, typed: Typed): Wrong {
  const wrong: Wrong = {};
  if (typed.email.length > 254 || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(typed.email)) wrong.email = BAD_EMAIL;
  if (step.code && !/^\d{6}$/.test(typed.code)) wrong.code = step.second ? BAD_APP_CODE : BAD_CODE;
  if (step.password && !typed.password) {
    wrong.password = step.newPassword ? "Choose a password." : "Enter your password.";
  } else if (step.newPassword && typed.password.length < 10) {
    wrong.password = SHORT_PASSWORD;
  } else if (step.password && typed.password.length > 128) {
    wrong.password = "Use at most 128 characters for the password.";
  }
  return wrong;
}

/** Where a refusal by the server belongs. Empty: it is about no field, or no one field. */
export function wrongFields(step: Step, problem: string, fields: readonly string[]): Wrong {
  if (problem === "wrong-code") return { code: step.second ? WRONG_APP_CODE : explain(problem) };
  if (problem === "weak-password") return { password: explain(problem) };
  if (problem !== "invalid-request") return {};
  const wrong: Wrong = {};
  if (fields.includes("email")) wrong.email = BAD_EMAIL;
  if (fields.includes("code")) wrong.code = BAD_CODE;
  if (fields.includes("password")) wrong.password = "This password cannot be used. Choose a different one.";
  return wrong;
}
