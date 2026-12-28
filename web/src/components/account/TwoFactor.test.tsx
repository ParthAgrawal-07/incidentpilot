import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { DeleteAccount } from "./DeleteAccount";
import { SignInForm } from "./SignInForm";
import { TwoFactor } from "./TwoFactor";

const router = { push: vi.fn(), refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

let sent: [string, unknown][] = [];
let answers: Record<string, { status: number; problem?: string; data?: unknown }> = {};

beforeEach(() => {
  sent = [];
  answers = {};
  router.push.mockClear();
  router.refresh.mockClear();
  vi.stubGlobal("fetch", async (path: string, options: RequestInit = {}) => {
    sent.push([path, JSON.parse(String(options.body))]);
    const { status, problem, data } = answers[path] ?? { status: 204 };
    const body = problem ? { type: `urn:incidentpilot:problem:${problem}` } : data;
    return new Response(body ? JSON.stringify(body) : null, { status });
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));
const fill = (label: string, text: string) => userEvent.type(screen.getByLabelText(label), text);

it("asks for the code after the password, and sends all three together", async () => {
  answers["/v1/auth/login"] = { status: 403, problem: "code-needed" };
  render(<SignInForm first="signin" />);
  await fill("Email", "ada@example.org");
  await fill("Password", "the right one");
  await press("Sign in");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Enter your code");
  expect(screen.queryByLabelText("Password")).toBeNull();

  answers["/v1/auth/login"] = { status: 422, problem: "wrong-code" };
  await fill("Code from your app", "111111");
  await press("Sign in");
  expect(screen.getByText(/wrong or was used already/)).toBeTruthy();
  expect(router.push).not.toHaveBeenCalled();

  answers["/v1/auth/login"] = { status: 200, data: { email: "ada@example.org" } };
  await userEvent.clear(screen.getByLabelText("Code from your app"));
  await fill("Code from your app", "222222");
  await press("Sign in");
  expect(sent.at(-1)).toEqual([
    "/v1/auth/login",
    { email: "ada@example.org", password: "the right one", code: "222222" },
  ]);
  expect(router.push).toHaveBeenCalledWith("/history");
});

it("cannot be opened at the second step", () => {
  render(<SignInForm first="signin" />);
  expect(screen.getByLabelText("Password")).toBeTruthy();
});

it("shows the key as a QR code and as text, and turns on with a first code", async () => {
  const uri = "otpauth://totp/IncidentPilot%3Aada?secret=ABCDEFGH2345&issuer=IncidentPilot";
  answers["/v1/account/two-factor/start"] = { status: 200, data: { key: "ABCDEFGH2345", uri } };
  render(<TwoFactor on={false} offered />);
  await userEvent.click(screen.getByText("Two-factor sign-in: off"));
  await fill("Your password", "secret password");
  await press("Set up");
  const squares = screen.getByRole("img", { name: /QR code/ }).querySelector("path")?.getAttribute("d");
  expect(squares?.length).toBeGreaterThan(1000);
  expect(screen.getByText("ABCD EFGH 2345")).toBeTruthy();
  await press("Turn on");
  expect(sent).toHaveLength(1); // no code yet
  await fill("Code from your app", "123456");
  await press("Turn on");
  expect(sent.at(-1)).toEqual([
    "/v1/account/two-factor/finish",
    { password: "secret password", code: "123456" },
  ]);
  expect(router.refresh).toHaveBeenCalled();
  expect(screen.queryByText("ABCD EFGH 2345")).toBeNull();
  expect(localStorage.length + sessionStorage.length).toBe(0);
});

it("turns off with the password and a code, and is hidden where it is not offered", async () => {
  const { container, rerender } = render(<TwoFactor on={false} offered={false} />);
  expect(container.innerHTML).toBe("");
  rerender(<TwoFactor on offered={false} />);
  await userEvent.click(screen.getByText("Two-factor sign-in: on"));
  await fill("Your password", "secret password");
  await fill("Code from your app", "123456");
  await press("Turn off");
  expect(sent).toEqual([
    ["/v1/account/two-factor/stop", { password: "secret password", code: "123456" }],
  ]);
});

it("deletes a protected account only with a code", async () => {
  render(<DeleteAccount twoFactor />);
  await userEvent.click(screen.getByText("Delete account"));
  await fill("Your password", "secret password");
  await press("Delete my account");
  expect(sent).toEqual([]);
  await fill("Code from your app", "123456");
  await press("Delete my account");
  expect(sent).toEqual([["/v1/account/delete", { password: "secret password", code: "123456" }]]);
});
