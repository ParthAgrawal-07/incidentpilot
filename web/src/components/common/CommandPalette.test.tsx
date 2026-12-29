import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { commands, search } from "@/lib/commands";

import { CommandPalette } from "./CommandPalette";
import { ThemeSwitch } from "./ThemeSwitch";

const router = { push: vi.fn(), refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const RUN = {
  run_id: "r1", preset: "charges-fail", title: "Charges are failing", started_at: "2026-12-19T12:00:00Z",
  status: "succeeded", finding: "a negative fee", seconds: 40,
};

beforeEach(() => {
  router.push.mockClear();
  HTMLElement.prototype.scrollIntoView = vi.fn();
  // jsdom has the element but not its methods.
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  vi.stubGlobal("fetch", async () => Response.json([RUN]));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  delete document.documentElement.dataset.theme;
});

const dialog = () => screen.queryByRole("dialog");
const chosen = () => within(dialog()!).getByRole("option", { selected: true }).textContent;

it("opens with Ctrl+K, finds a page and goes there with Enter", async () => {
  render(<CommandPalette signedIn={false} />);
  expect(dialog()).toBeNull();
  await userEvent.keyboard("{Control>}k{/Control}");
  const box = screen.getByRole("combobox");
  box.focus(); // showModal does this in a browser
  await userEvent.keyboard("self-ho");
  expect(screen.queryAllByRole("option")).toHaveLength(0);
  await userEvent.clear(box);
  await userEvent.keyboard("own serv");
  expect(chosen()).toContain("Run it on your own services");
  const option = screen.getByRole("option", { selected: true });
  expect(box.getAttribute("aria-activedescendant")).toBe(option.id);
  await userEvent.keyboard("{Enter}");
  expect(router.push).toHaveBeenCalledWith("/#self-host");
  expect(dialog()).toBeNull();
  await userEvent.keyboard("{Meta>}k{/Meta}");
  expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("");
  await userEvent.keyboard("{Meta>}k{/Meta}");
  expect(dialog()).toBeNull();
});

it("goes round the list with the arrow keys", async () => {
  render(<CommandPalette signedIn={false} />);
  await userEvent.click(screen.getByRole("button", { name: "Search and commands" }));
  screen.getByRole("combobox").focus();
  const first = chosen();
  await userEvent.keyboard("{ArrowUp}");
  expect(chosen()).toContain("colours");
  await userEvent.keyboard("{ArrowDown}");
  expect(chosen()).toBe(first);
});

it("finds a signed-in person's investigations by what they found", async () => {
  render(<CommandPalette signedIn />);
  await userEvent.click(screen.getByRole("button", { name: "Search and commands" }));
  await userEvent.type(screen.getByRole("combobox"), "negative");
  await userEvent.click(await screen.findByRole("option", { name: /a negative fee/ }));
  expect(router.push).toHaveBeenCalledWith("/run?run=r1&demo=charges-fail");
});

it("changes the colours, and the switch in the header follows", async () => {
  document.documentElement.dataset.theme = "dark";
  render(<><CommandPalette signedIn={false} /><ThemeSwitch first="dark" /></>);
  await userEvent.click(screen.getByRole("button", { name: "Search and commands" }));
  await userEvent.type(screen.getByRole("combobox"), "light{Enter}");
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(screen.getByRole("button", { name: "Use dark colours" })).toBeTruthy();
});

it("offers signing out only to someone signed in, and opens a pasted id", () => {
  const labels = (signedIn: boolean) => commands(signedIn, "dark").map((one) => one.label);
  expect(labels(true)).toContain("Sign out");
  expect(labels(true)).not.toContain("Sign in");
  expect(labels(false)).toContain("Sign in");
  expect(labels(false)).not.toContain("Sign out");
  const id = "0f8fad5b-d9cb-469f-a165-70867728950e";
  expect(search(commands(false, "dark"), ` ${id} `).map((one) => one.href)).toEqual([`/run?run=${id}`]);
});
