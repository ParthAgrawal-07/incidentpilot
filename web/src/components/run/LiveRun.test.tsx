import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { Connection } from "@/lib/useRun";

import { LiveRun } from "./LiveRun";

let connection: Connection = "connecting";
vi.mock("@/lib/useRun", () => ({
  useRun: () => ({ run: null, report: null, events: [], connection }),
}));

afterEach(cleanup);

it("shows the report's shape while it loads, and says so in words", () => {
  connection = "connecting";
  const { container } = render(<LiveRun runId="r1" />);
  expect(container.querySelector("main")?.getAttribute("aria-busy")).toBe("true");
  expect(container.querySelectorAll(".skeleton").length).toBeGreaterThan(0);
  expect(screen.getByRole("status").textContent).toContain("Connecting");
});

it("stops promising a report that will not come", () => {
  connection = "missing";
  const { container } = render(<LiveRun runId="r1" />);
  expect(container.querySelector(".skeleton")).toBeNull();
  expect(screen.getByRole("link").getAttribute("href")).toBe("/#examples");
});
