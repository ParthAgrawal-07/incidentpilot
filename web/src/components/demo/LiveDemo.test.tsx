import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { DemoStatus, Stage } from "@/lib/types";

import { LiveDemo } from "./LiveDemo";

const push = vi.fn();
const router = { push, refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const FREE: DemoStatus = { current: null, own_key: true, error: null };
const KEY = `gsk_${"a".repeat(30)}`;
const at = (stage: Stage, run_id: string | null = null): DemoStatus => ({
  ...FREE,
  current: { preset: "stock-is-slow", stage, run_id },
});

let sent: unknown[] = [];

function serve(status: DemoStatus | null, post = { status: 202, body: at("warming_up") as unknown }) {
  vi.stubGlobal("fetch", async (_path: string, options: RequestInit = {}) => {
    if (options.method === "POST") {
      sent.push(JSON.parse(String(options.body)));
      return new Response(JSON.stringify(post.body), { status: post.status });
    }
    if (!status) throw new TypeError("offline");
    return new Response(JSON.stringify(status));
  });
}

const button = (name: string) => screen.findByRole<HTMLButtonElement>("button", { name });

beforeEach(() => {
  sent = [];
  push.mockClear();
  sessionStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("starts the picked failure and shows the stages", async () => {
  serve(FREE);
  render(<LiveDemo />);
  await userEvent.click(screen.getByLabelText(/Stock checks are slow/));
  await userEvent.click(await button("Break the shop"));
  expect(sent).toEqual([{ preset: "stock-is-slow" }]);
  expect((await button("Preparing the incident")).disabled).toBe(true);
  expect(screen.getByText("Sending normal shoppers").getAttribute("aria-current")).toBe("step");
});

it("opens the investigation of a demo this visitor started", async () => {
  serve(FREE, { status: 202, body: at("investigating", "r1") });
  render(<LiveDemo />);
  await userEvent.click(await button("Break the shop"));
  await waitFor(() => expect(push).toHaveBeenCalledWith("/run?run=r1&demo=stock-is-slow"));
});

it("lets others watch, and does not take them there by itself", async () => {
  serve(at("investigating", "r1"));
  render(<LiveDemo />);
  const watch = await button("Watch the investigation");
  expect(push).not.toHaveBeenCalled();
  expect(screen.getByRole("img").getAttribute("aria-label")).toContain("inventory is broken");
  await userEvent.click(watch);
  expect(push).toHaveBeenCalledWith("/run?run=r1&demo=stock-is-slow");
});

it("offers the visitor's own key when the free demos are used up", async () => {
  serve(FREE, { status: 429, body: {} });
  const { container } = render(<LiveDemo />);
  await waitFor(() => expect(container.querySelector("details")).not.toBeNull());
  await userEvent.click(await button("Break the shop"));
  expect(await screen.findByText(/Today's free demos are used up/)).toBeTruthy();
  expect(container.querySelector("details")?.open).toBe(true);
});

it("checks an own key, sends it once and forgets it", async () => {
  serve(FREE);
  render(<LiveDemo />);
  await userEvent.click(await screen.findByText("Use your own Groq key"));
  const field = screen.getByLabelText<HTMLInputElement>("Groq API key");
  await userEvent.type(field, "not-a-key");
  await userEvent.click(await button("Break the shop"));
  expect(sent).toEqual([]);
  expect(await screen.findByText(/does not look like a Groq key/)).toBeTruthy();
  await userEvent.clear(field);
  await userEvent.type(field, KEY);
  await userEvent.click(await button("Break the shop"));
  await waitFor(() => expect(sent).toEqual([{ preset: "charges-fail", groq_api_key: KEY }]));
  expect(field.value).toBe("");
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain("gsk_");
});

it("points to the recordings when the server is down", async () => {
  serve(null);
  render(<LiveDemo />);
  expect(await screen.findByText(/offline right now. The recorded investigations/)).toBeTruthy();
  expect((await button("Break the shop")).disabled).toBe(true);

  serve(FREE);
  await userEvent.click(await button("Try again"));
  await waitFor(async () => expect((await button("Break the shop")).disabled).toBe(false));
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

it("shows the first stage at once, and takes it back when the demo did not start", async () => {
  let refuse = (_: Response) => {};
  vi.stubGlobal("fetch", (_path: string, options: RequestInit = {}) =>
    options.method === "POST"
      ? new Promise<Response>((resolve) => (refuse = resolve))
      : Promise.resolve(new Response(JSON.stringify(FREE))),
  );
  render(<LiveDemo />);
  await userEvent.click(await button("Break the shop"));
  // The server has not answered yet.
  expect((await button("Preparing the incident")).disabled).toBe(true);
  expect(screen.getByText("Sending normal shoppers").getAttribute("aria-current")).toBe("step");

  refuse(new Response("{}", { status: 500 }));
  expect((await button("Break the shop")).disabled).toBe(false);
  expect(screen.getByText("Sending normal shoppers").getAttribute("aria-current")).toBeNull();
  expect(screen.getByText(/The demo did not start/)).toBeTruthy();
});

it("keeps the stages and the place for a key on the page from the start", () => {
  serve(FREE);
  const { container } = render(<LiveDemo />);
  expect(container.querySelectorAll(".steps li")).toHaveLength(3);
  expect(container.querySelector(".own-key-space")).not.toBeNull();
});

it("remembers the picked failure in this tab, and nothing it does not know", async () => {
  serve(FREE);
  const picked = () => screen.getByRole<HTMLInputElement>("radio", { checked: true }).value;
  render(<LiveDemo />);
  await userEvent.click(screen.getByLabelText(/Orders are timing out/));
  cleanup();
  render(<LiveDemo />);
  expect(picked()).toBe("orders-time-out");
  cleanup();
  sessionStorage.setItem("incidentpilot:draft:preset", "drop-tables");
  render(<LiveDemo />);
  expect(picked()).toBe("charges-fail");
});
