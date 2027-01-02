import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Toasts } from "@/components/common/Toasts";
import { nextPage } from "@/lib/api";
import { forgetOlder } from "@/lib/olderRuns";
import { STEPS, wrongFields } from "@/lib/signin";
import type { Device, HistoryEntry } from "@/lib/types";

import { DeleteAccount } from "./DeleteAccount";
import { Devices } from "./Devices";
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
  sessionStorage.clear();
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
/** What a field says is wrong with it, the way a screen reader finds it. */
function problemAt(field: HTMLElement): string {
  expect(field.getAttribute("aria-invalid")).toBe("true");
  const ids = (field.getAttribute("aria-describedby") ?? "").split(" ");
  return document.getElementById(ids.at(-1) ?? "")?.textContent ?? "";
}
const title = () => screen.getByRole("heading", { level: 1 }).textContent;

it("creates an account, confirms the code and then signs in", async () => {
  render(<SignInForm first="signup" />);
  await userEvent.type(screen.getByLabelText("Email"), "ada@example.org");
  await userEvent.type(screen.getByLabelText(/Choose a password/), "too short");
  await press("Create account");
  const password = screen.getByLabelText(/Choose a password/);
  expect(problemAt(password)).toContain("at least 10 characters");
  expect(document.activeElement).toBe(password);
  expect(sent).toEqual([]);
  await userEvent.type(password, " no more");
  expect(password.getAttribute("aria-invalid")).toBeNull();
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
  // The address stays in this tab, for a look at the mail app. The password and the code do not.
  expect({ ...sessionStorage }).toEqual({ "incidentpilot:draft:email": "ada@example.org" });
  expect(localStorage.length).toBe(0);
  cleanup();
  render(<SignInForm first="confirm" />);
  expect(screen.getByLabelText<HTMLInputElement>("Email").value).toBe("ada@example.org");
});

it("marks every wrong field at once and goes to the first", async () => {
  render(<SignInForm first="reset" />);
  await press("Save new password");
  const [email, code, password] = ["Email", "Code from the email", "New password"].map((name) =>
    screen.getByLabelText(name),
  ) as [HTMLElement, HTMLElement, HTMLElement];
  expect(problemAt(email)).toContain("Enter your email address");
  expect(problemAt(code)).toContain("6 digits");
  expect(problemAt(password)).toBe("Choose a password.");
  expect(document.activeElement).toBe(email);
  expect(sent).toEqual([]);
});

it("puts what the server refused at its field", async () => {
  answers["/v1/auth/confirm"] = { status: 422, problem: "wrong-code" };
  render(<SignInForm first="confirm" />);
  await userEvent.type(screen.getByLabelText("Email"), "ada@example.org");
  await userEvent.type(screen.getByLabelText("Code from the email"), "000000");
  await press("Confirm email");
  expect(problemAt(screen.getByLabelText("Code from the email"))).toContain("wrong or too old");
  expect(screen.getByRole("alert").textContent).toBe("");
  expect(wrongFields(STEPS.signin, "invalid-request", ["email"])).toEqual({
    email: "Enter your email address, like ada@example.org.",
  });
  expect(wrongFields(STEPS.signin, "too-many-attempts", [])).toEqual({});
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

it("goes back to the form that asked for an account, through every step", async () => {
  answers["/v1/auth/login"] = { status: 200 };
  render(<SignInForm first="signup" after="/investigate" />);
  await press("I have an account");
  expect(window.location.search).toBe("?to=investigate");
  await userEvent.type(screen.getByLabelText("Email"), "ada@example.org");
  await userEvent.type(screen.getByLabelText("Password"), "the right one");
  await press("Sign in");
  expect(router.push).toHaveBeenCalledWith("/investigate");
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

it("shows older investigations, once each, until there are no more", async () => {
  const run = (id: string, day: number): HistoryEntry => ({
    run_id: id,
    preset: "charges-fail",
    title: `Run ${id}`,
    started_at: `2026-12-${day}T12:00:00Z`,
    status: "succeeded",
    finding: "a cause",
    seconds: 40,
  });
  const pages: Record<string, Response> = {
    "/v1/account/runs?before=a": new Response(JSON.stringify([run("r2", 19), run("r3", 18)]), {
      headers: { Link: '</v1/account/runs?before=b>; rel="next"' },
    }),
    "/v1/account/runs?before=b": new Response(JSON.stringify([run("r4", 17)])),
  };
  const down = vi.fn(async (path: string) => pages[path] ?? new Response(null, { status: 503 }));
  vi.stubGlobal("fetch", down);
  const names = () => screen.getAllByRole("link").map((link) => link.querySelector("b")?.textContent);

  const { rerender } = render(<HistoryList runs={[run("r1", 20), run("r2", 19)]} older="/v1/account/runs?before=a" />);
  await press("Show older");
  expect(names()).toEqual(["Run r1", "Run r2", "Run r3"]);

  // A new run pushes r2 off the first page; it stays in the list.
  rerender(<HistoryList runs={[run("r0", 21), run("r1", 20)]} older="/v1/account/runs?before=z" />);
  expect(names()).toEqual(["Run r0", "Run r1", "Run r2", "Run r3"]);
  await press("Show older");
  expect(names()).toEqual(["Run r0", "Run r1", "Run r2", "Run r3", "Run r4"]);
  expect(screen.queryByRole("button", { name: "Show older" })).toBeNull();
});

const RUN: HistoryEntry = {
  run_id: "r1",
  preset: "charges-fail",
  title: "Charges are failing",
  started_at: "2026-12-19T12:00:00Z",
  status: "succeeded",
  finding: "a cause",
  seconds: 40,
};
const listed = () => screen.queryAllByRole("link").map((link) => link.getAttribute("href"));

it("has the older pages again when the same person comes back, and nobody else", async () => {
  const older = { ...RUN, run_id: "r0", started_at: "2026-12-18T12:00:00Z" };
  vi.stubGlobal("fetch", async () => new Response(JSON.stringify([older])));
  const page = (owner: string) => <HistoryList runs={[RUN]} older="/v1/account/runs?before=a" owner={owner} />;
  render(page("ada@example.org"));
  await press("Show older");
  expect(listed()).toHaveLength(2);
  cleanup();

  render(page("bob@example.org"));
  expect(listed()).toHaveLength(1);
  cleanup();
  render(page("bob@example.org"));
  await press("Show older");
  cleanup();
  render(page("bob@example.org"));
  expect(listed()).toHaveLength(2);
  expect(screen.queryByRole("button", { name: "Show older" })).toBeNull();
  forgetOlder(); // signed out
  cleanup();
  render(page("bob@example.org"));
  expect(listed()).toHaveLength(1);
  expect(localStorage.length + sessionStorage.length).toBe(0);
});

it("asks for a new code once, however often the button is pressed", async () => {
  let arrive = (_: Response) => {};
  const asked = vi.fn(() => new Promise<Response>((resolve) => (arrive = resolve)));
  vi.stubGlobal("fetch", asked);
  render(<SignInForm first="confirm" />);
  await userEvent.type(screen.getByLabelText("Email"), "ada@example.org");
  const again = screen.getByRole<HTMLButtonElement>("button", { name: /new code/i });
  await userEvent.dblClick(again);
  expect(asked).toHaveBeenCalledTimes(1);
  arrive(new Response(null, { status: 202 }));
  await waitFor(() => expect(again.disabled).toBe(false));
});

it("removes a run from the history, and puts it back in its place", async () => {
  const older = { ...RUN, run_id: "r0", title: "Stock checks are slow", started_at: "2026-12-18T12:00:00Z" };
  const { rerender } = render(<><HistoryList runs={[RUN, older]} /><Toasts /></>);
  const before = listed();
  await press("Remove Charges are failing from your history");
  expect(listed()).toEqual([before[1]]);
  // Meanwhile the server renders the page again, without the removed run.
  rerender(<><HistoryList runs={[older]} /><Toasts /></>);
  await press("Undo");
  expect(listed()).toEqual(before);
  expect(sent).toEqual([
    ["/v1/account/runs/remove", { run_id: "r1" }],
    ["/v1/account/runs/restore", { run_id: "r1" }],
  ]);
  expect(router.refresh).toHaveBeenCalled();
});

it("keeps a run that the server did not remove", async () => {
  answers["/v1/account/runs/remove"] = { status: 503 };
  render(<><HistoryList runs={[RUN]} /><Toasts /></>);
  await press("Remove Charges are failing from your history");
  expect(listed()).toHaveLength(1);
  const said = screen.getAllByRole("alert").map((one) => one.textContent).join(" ");
  expect(said).toContain("could not be removed");
});

it("says when older investigations could not load, and lets you try again", async () => {
  vi.stubGlobal("fetch", async () => new Response(null, { status: 503 }));
  render(<HistoryList runs={[]} older="/v1/account/runs?before=a" />);
  await press("Show older");
  expect(screen.getByRole("status").textContent).toContain("could not load");
  expect(screen.getByRole("button", { name: "Show older" })).toBeTruthy();
});

it("follows a next page only on this site", () => {
  expect(nextPage('</v1/account/runs?limit=2&before=x>; rel="next"')).toBe("/v1/account/runs?limit=2&before=x");
  expect(nextPage('<//evil.example/x>; rel="next"')).toBeNull();
  expect(nextPage('<https://evil.example/x>; rel="next"')).toBeNull();
  expect(nextPage(null)).toBeNull();
});

it("deletes nothing without the right password", async () => {
  answers["/v1/account/delete"] = { status: 401, problem: "wrong-credentials" };
  render(<DeleteAccount />);
  await userEvent.click(screen.getByText("Delete account"));
  await userEvent.type(screen.getByLabelText("Your password"), "nope");
  await press("Delete my account");
  expect(sent).toEqual([["/v1/account/delete", { password: "nope" }]]);
  expect(problemAt(screen.getByLabelText("Your password"))).toBe("Wrong password. Nothing was deleted.");
  expect(router.push).not.toHaveBeenCalled();
});

describe("signed-in devices", () => {
  const device = (id: string, name: string, current = false): Device => ({
    id, name, current, opened_at: "2026-12-29T04:00:00Z", last_seen_at: "2026-12-29T05:00:00Z",
  });
  const rows = () => screen.getAllByRole("listitem").map((row) => row.textContent);

  async function open(devices: Device[]) {
    vi.stubGlobal("fetch", async (path: string, options: RequestInit = {}) => {
      if (path === "/v1/account/devices") return Response.json(devices);
      sent.push([path, JSON.parse(String(options.body))]);
      return new Response(null, { status: answers[path]?.status ?? 204 });
    });
    render(<><Devices /><Toasts /></>);
    screen.getByText("Signed-in devices").closest("details")!.open = true;
    await waitFor(() => expect(rows()).toHaveLength(devices.length));
  }

  it("signs one out, then all the others", async () => {
    await open([device("1", "Chrome on Mac", true), device("2", "Safari on iPhone"), device("3", "")]);
    expect(rows()[0]).toBe("Chrome on MacThis device");
    await press("Sign out Safari on iPhone");
    expect(await screen.findByText("Safari on iPhone is signed out.")).toBeTruthy();
    expect(rows()).toHaveLength(2);
    await press("Sign out everywhere else");
    expect(rows()).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Sign out everywhere else" })).toBeNull();
    expect(sent).toEqual([
      ["/v1/account/devices/remove", { device_id: "2" }],
      ["/v1/account/devices/remove-others", {}],
    ]);
  });

  it("keeps a device that the server did not sign out", async () => {
    answers["/v1/account/devices/remove"] = { status: 503 };
    await open([device("1", "Chrome on Mac", true), device("2", "Safari on iPhone")]);
    await press("Sign out Safari on iPhone");
    expect(await screen.findByText(/Nothing was signed out/)).toBeTruthy();
    expect(rows()).toHaveLength(2);
  });
});

it("removes several investigations together, and puts them all back", async () => {
  const more = ["r2", "r3"].map((run_id, n) => ({ ...RUN, run_id, title: `Run ${run_id}`, started_at: `2026-12-1${n}T12:00:00Z` }));
  render(<><HistoryList runs={[RUN, ...more]} /><Toasts /></>);
  const before = listed();
  await press("Select several");
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Remove" }).disabled).toBe(true);
  await press("Select all 3 shown");
  await userEvent.click(screen.getByRole("checkbox", { name: "Select Run r2" }));
  await press("Remove 2");
  expect(listed()).toEqual(["/run?run=r2&demo=charges-fail"]);
  expect(await screen.findByText("Removed 2 investigations from your history.")).toBeTruthy();
  await press("Undo");
  expect(listed()).toEqual(before);
  const both = { run_ids: ["r1", "r3"] };
  expect(sent).toHaveLength(2);
  expect(sent.map(([, body]) => (body as typeof both).run_ids.toSorted())).toEqual([both.run_ids, both.run_ids]);
});

it("names at most 40 investigations in one request", async () => {
  const many = Array.from({ length: 45 }, (_, n) => ({ ...RUN, run_id: `r${n}` }));
  render(<HistoryList runs={many} />);
  await press("Select several");
  await press("Select all 45 shown");
  await press("Remove 45");
  expect(sent.map(([, body]) => (body as { run_ids: string[] }).run_ids.length)).toEqual([40, 5]);
  expect(listed()).toEqual([]);
});
