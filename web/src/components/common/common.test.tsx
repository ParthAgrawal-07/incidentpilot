import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { SignOutButton } from "@/components/account/SignOutButton";
import { themeNamed } from "@/lib/theme";
import { current, dismiss, toast } from "@/lib/toast";

import { ThemeSwitch } from "./ThemeSwitch";
import { Toasts } from "./Toasts";

const router = { push: vi.fn(), refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

beforeEach(() => {
  vi.useFakeTimers();
  router.push.mockClear();
});
afterEach(() => {
  cleanup();
  for (const { id } of current()) dismiss(id);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

it("shows a message for a while, and longer while someone is on it", async () => {
  render(<Toasts />);
  act(() => void toast("You are signed out."));
  const message = screen.getByText("You are signed out.").closest(".toast");
  expect(screen.getByRole("status").contains(message)).toBe(true);
  fireEvent.mouseEnter(message as Element);
  await wait(60_000);
  expect(screen.queryByText("You are signed out.")).not.toBeNull();
  fireEvent.mouseLeave(message as Element);
  await wait(6_000);
  expect(screen.queryByText("You are signed out.")).toBeNull();
});

it("says a problem at once and can be closed", () => {
  render(<Toasts />);
  act(() => void toast("That did not work.", { bad: true }));
  expect(screen.getByRole("alert").textContent).toContain("That did not work.");
  fireEvent.click(screen.getByRole("button", { name: "Close this message" }));
  expect(screen.queryByText("That did not work.")).toBeNull();
});

it("runs a message's action once and closes it", () => {
  const run = vi.fn();
  render(<Toasts />);
  act(() => void toast("Removed.", { action: { label: "Undo", run } }));
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(run).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Removed.")).toBeNull();
});

it("keeps the three newest and never says the same thing twice", () => {
  for (const text of ["a", "b", "b", "c", "d"]) toast(text);
  expect(current().map((one) => one.text)).toEqual(["b", "c", "d"]);
});

it("keeps one Undo for each thing, even when the words are the same", () => {
  const action = { label: "Undo", run: vi.fn() };
  toast("Removed.", { action });
  toast("Removed.", { action });
  expect(current()).toHaveLength(2);
});

it("changes the colours at once and remembers them", () => {
  render(<ThemeSwitch first="dark" />);
  fireEvent.click(screen.getByRole("button", { name: "Use light colours" }));
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(document.cookie).toContain("theme=light");
  fireEvent.click(screen.getByRole("button", { name: "Use dark colours" }));
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(document.cookie).toContain("theme=dark");
});

it("is dark unless the cookie says light", () => {
  expect([undefined, "", "light", "dark", "<script>"].map(themeNamed)).toEqual([
    "dark", "dark", "light", "dark", "dark",
  ]);
});

it("says it when signing out did not work, and stays where it is", async () => {
  vi.stubGlobal("fetch", async () => new Response(null, { status: 503 }));
  render(
    <>
      <SignOutButton email="ada@example.org" />
      <Toasts />
    </>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  await wait(0);
  expect(screen.getByRole("alert").textContent).toContain("still signed in");
  expect(router.push).not.toHaveBeenCalled();
});
