import { cleanup, render, screen, within } from "@testing-library/react";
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
  expect(rows().length).toBeLessThan(total);
  expect(rows().some((row) => row.textContent?.includes("#9"))).toBe(true);
  await user.click(screen.getByRole("button", { name: "Clear search" }));
  expect(rows()).toHaveLength(total);
});
