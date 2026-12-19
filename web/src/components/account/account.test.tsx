import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { HistoryEntry } from "@/lib/types";

import { DeleteAccount } from "./DeleteAccount";
import { HistoryList } from "./HistoryList";
import { SignInForm } from "./SignInForm";

const router = { push: vi.fn(), refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

let sent: [string, unknown][] = [];
let answers: Record<string, { status: number; problem?: string }> = {};

beforeEach(() => {
  sent = [];
  answers = {};
  router.push.mockClear();
  vi.stubGlobal("fetch", async (path: string, options: RequestInit = {}) => {
    sent.push([path, JSON.parse(String(options.body))]);
    const { status, problem } = answers[path] ?? { status: 204 };
    const body = problem ? JSON.stringify({ type: `urn:incidentpilot:problem:${problem}` }) : null;
    return new Response(body, { status });
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));
const title = () => screen.getByRole("heading", { level: 1 }).textContent;

it("creates an account, confirms the code and then signs in", async () => {
  render(<SignInForm first="signup" />);
  await userEvent.type(screen.getByLabelText("Email"), "ada@example.org");
  await userEvent.type(screen.getByLabelText(/Choose a password/), "too short");
  await press("Create account");
  expect(screen.getByRole("alert").textContent).toContain("at least 10 characters");
  expect(sent).toEqual([]);
  await userEvent.type(screen.getByLabelText(/Choose a password/), " no more");
  await press("Create account");
  expect(title()).toBe("Check your email");
  await userEvent.type(screen.getByLabelText("Code from the email"), "123456");
  await press("Confirm email");
  expect(title()).toBe("Sign in");
  expect(screen.getByRole("alert").textContent).toContain("Email confirmed");
  expect(screen.getByLabelText<HTMLInputElement>("Password").value).toBe("");
  expect(sent).toEqual([
    ["/v1/auth/signup", { email: "ada@example.org", password: "too short no more" }],
    ["/v1/auth/confirm", { email: "ada@example.org", code: "123456" }],
  ]);
  expect(localStorage.length + sessionStorage.length).toBe(0);
});

it("explains a wrong password, and sends an unconfirmed address to the code", async () => {
  answers["/v1/auth/login"] = { status: 401, problem: "wrong-credentials" };
  render(<SignInForm first="signin" />);
  await userEvent.type(screen.getByLabelText("Email"), "ada@example.org");
  await userEvent.type(screen.getByLabelText("Password"), "a guess");
  await press("Sign in");
  expect(screen.getByRole("alert").textContent).toBe("Wrong email or password.");
  answers["/v1/auth/login"] = { status: 403, problem: "not-confirmed" };
  await press("Sign in");
  expect(title()).toBe("Check your email");
});

it("opens the history after signing in", async () => {
  answers["/v1/auth/login"] = { status: 200 };
  render(<SignInForm first="signin" />);
  await userEvent.type(screen.getByLabelText("Email"), "ada@example.org");
  await userEvent.type(screen.getByLabelText("Password"), "the right one");
  await press("Sign in");
  expect(router.push).toHaveBeenCalledWith("/history");
});

it("lists runs with what each one found", () => {
  const run: HistoryEntry = {
    run_id: "r1",
    preset: "charges-fail",
    title: "Charges are failing",
    started_at: "2026-12-19T12:00:00Z",
    status: "succeeded",
    finding: "<b>cause</b>",
    seconds: 41.6,
  };
  render(<HistoryList runs={[run, { ...run, run_id: "r2", status: "partial", finding: null }]} />);
  const [first, second] = screen.getAllByRole("link");
  expect(first?.getAttribute("href")).toBe("/run?run=r1&demo=charges-fail");
  expect(first?.textContent).toContain("<b>cause</b>");
  expect(first?.textContent).toContain("Took 42 seconds");
  expect(second?.textContent).toContain("It did not name a root cause.");
  expect(second?.textContent).toContain("Ended early");
});

it("deletes nothing without the right password", async () => {
  answers["/v1/account/delete"] = { status: 401, problem: "wrong-credentials" };
  render(<DeleteAccount />);
  await userEvent.click(screen.getByText("Delete account"));
  await userEvent.type(screen.getByLabelText("Your password"), "nope");
  await press("Delete my account");
  expect(sent).toEqual([["/v1/account/delete", { password: "nope" }]]);
  expect(screen.getByRole("alert").textContent).toContain("Nothing was deleted");
  expect(router.push).not.toHaveBeenCalled();
});
