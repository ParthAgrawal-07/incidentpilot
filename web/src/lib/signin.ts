/** The steps of signing in, creating an account and resetting a password. */

export type StepName = "signin" | "signup" | "confirm" | "forgot" | "reset";

export interface Step {
  title: string;
  button: string;
  path: string;
  hint: string;
  /** Label of the password field; absent when the step has none. */
  password?: string;
  newPassword?: boolean;
  code?: boolean;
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
  return name !== undefined && Object.hasOwn(STEPS, name) ? (name as StepName) : "signin";
}

const PROBLEMS: ReadonlyMap<string, string> = new Map([
  ["wrong-credentials", "Wrong email or password."],
  ["wrong-code", "This code is wrong or too old. Check it, or send a new one."],
  ["weak-password", "This password is too easy to guess. Choose a different one."],
  ["too-many-attempts", "Too many attempts. Wait 15 minutes, then try again."],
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

/** The first thing wrong with what was typed, or null. */
export function check(step: Step, typed: Typed): { field: keyof Typed; message: string } | null {
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(typed.email)) {
    return { field: "email", message: "Enter your email address, like ada@example.org." };
  }
  if (step.code && !/^\d{6}$/.test(typed.code)) {
    return { field: "code", message: "Enter the 6 digits from the email." };
  }
  if (step.newPassword && typed.password.length < 10) {
    return { field: "password", message: "Use at least 10 characters for the password." };
  }
  if (step.password && !typed.password) {
    return { field: "password", message: "Enter your password." };
  }
  return null;
}
