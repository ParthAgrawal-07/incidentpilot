import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";

import { recording } from "@/lib/examples";
import { Investigation } from "./Investigation";

const sample = recording("orders-time-out");
if (!sample) throw new Error("Missing orders example");
const { run, report } = sample;

afterEach(cleanup);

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
