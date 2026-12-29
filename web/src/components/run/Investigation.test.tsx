import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { Part } from "@/components/common/Part";
import { recording } from "@/lib/examples";
import { Investigation } from "./Investigation";

const sample = recording("orders-time-out");
if (!sample) throw new Error("Missing orders example");
const { run, report } = sample;

afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
  localStorage.clear();
});

it("leads with an incomplete run's reason and gives a direct link to the steps", () => {
  const partial = { ...run, status: "partial", reason: "Time budget exhausted" };
  render(<Investigation run={partial} report={report} state="Finished" />);
  const notice = screen.getByText("Partial results. Some steps did not finish.").parentElement!;
  expect(notice.textContent).toContain(partial.reason);
  expect(within(notice).getByRole("link").getAttribute("href")).toBe("#progress");
});

it("filters observations by query and preserves their original citation numbers", async () => {
  const user = userEvent.setup();
  render(<Investigation run={run} report={report} state="Finished" />);
  const evidence = screen.getByRole("region", { name: "Evidence" });
  const rows = () => within(evidence).queryAllByRole("listitem");
  const total = rows().length;
  const search = screen.getByRole("searchbox");
  await user.type(search, "service=\"orders\"");
  await waitFor(() => expect(rows().length).toBeLessThan(total)); // after a pause in the typing
  expect(rows().some((row) => row.textContent?.includes("#9"))).toBe(true);
  await user.click(screen.getByRole("button", { name: "Clear search" }));
  expect(rows()).toHaveLength(total);
});

it("puts the plain summary first for someone who is not an expert", () => {
  const plain = {
    what_happened: "Orders' calls to inventory are timing out.",
    what_to_do: "Check the connection from orders to inventory.",
    how_sure: "Confident: the metrics and the investigation agree.",
    seen_before: "The same kind of fault in orders has happened once before.",
  };
  render(<Investigation run={run} report={{ ...report, verified: { ...report.verified, plain } }} state="Finished" />);
  const short = screen.getByRole("region", { name: "In short" });
  expect(within(short).getByText(plain.what_to_do)).toBeTruthy();
  expect(within(short).getByText("Seen before")).toBeTruthy();
});

it("shows no plain summary before the critic has reviewed the run", () => {
  render(<Investigation run={run} report={{ ...report, reviewed: false }} state="Finished" />);
  expect(screen.queryByRole("region", { name: "In short" })).toBeNull();
});

it("offers the full report again when it could not load", async () => {
  const answers = [new Response(null, { status: 503 }), new Response("# The report")];
  vi.stubGlobal("fetch", async () => answers.shift());
  render(<Investigation run={run} report={report} state="Finished" />);
  const summary = screen.getByText("Full report (Markdown)");
  await userEvent.click(summary);
  await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByText("# The report")).toBeTruthy();
  vi.unstubAllGlobals();
});

it("keeps the rest of the page when one part breaks, and can try that part again", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {}); // React names the broken part there
  let broken = true;
  function Fragile() {
    if (broken) throw new Error("a value nobody expected");
    return <p>the timeline</p>;
  }
  render(<><p>the cause</p><Part name="The timeline"><Fragile /></Part></>);
  expect(screen.getByText("the cause")).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toContain("The timeline could not be shown");
  broken = false;
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByText("the timeline")).toBeTruthy();
  vi.restoreAllMocks();
});

it("filters observations by where they come from, together with the search", async () => {
  render(<Investigation run={run} report={report} state="Finished" />);
  const evidence = screen.getByRole("region", { name: "Evidence" });
  const rows = () => within(evidence).queryAllByRole("listitem").length;
  const total = rows();
  const logs = within(evidence).getByRole("button", { name: /^logs \d+$/ });
  await userEvent.click(logs);
  expect(logs.getAttribute("aria-pressed")).toBe("true");
  expect(rows()).toBe(Number(logs.textContent?.split(" ")[1]));
  expect(rows()).toBeLessThan(total);
  await userEvent.type(screen.getByRole("searchbox"), "no such words");
  await waitFor(() => expect(rows()).toBe(0));
  await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
  expect(rows()).toBe(total);
});

it("opens the observation that the address names", () => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  window.history.replaceState(null, "", "/run?example=orders-time-out#ev-3");
  render(<Investigation run={run} report={report} state="Finished" />);
  const opened = screen.getAllByRole("group").filter((one) => (one as HTMLDetailsElement).open && one.id);
  expect(opened.map((one) => one.id)).toEqual(["ev-3"]);
});

it("shows someone new around once, and again when asked", async () => {
  const scrolled = vi.fn();
  HTMLElement.prototype.scrollIntoView = scrolled;
  const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));
  render(<Investigation run={run} report={report} state="Finished" />);
  expect(screen.getByText(/First time here/)).toBeTruthy();
  await press("Show me around");
  const card = () => screen.queryByRole("dialog");
  expect(card()?.textContent).toContain("1 of 5");
  expect(document.getElementById("incident")?.hasAttribute("data-toured")).toBe(true);
  expect(document.activeElement).toBe(card());
  await press("Next");
  await press("Back");
  for (let i = 0; i < 4; i++) await press("Next");
  expect(card()?.textContent).toContain("How it got there");
  expect(document.querySelectorAll("[data-toured]")).toHaveLength(1);
  await press("Done");
  expect(card()).toBeNull();
  expect(document.querySelector("[data-toured]")).toBeNull();
  cleanup();

  render(<Investigation run={run} report={report} state="Finished" />);
  expect(screen.queryByText(/First time here/)).toBeNull();
  await press("Show me around");
  await userEvent.keyboard("{Escape}");
  expect(card()).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Show me around" }));
});
