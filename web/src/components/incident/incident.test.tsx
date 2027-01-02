import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { IncidentForm } from "./IncidentForm";

const router = { push: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const KEY = `gsk_${"Abc123".repeat(8)}`;
let sent: Record<string, unknown>[] = [];
let answer: { status: number; body: unknown };

beforeEach(() => {
  sent = [];
  router.push.mockClear();
  answer = { status: 202, body: { run_id: "a-run" } };
  vi.stubGlobal("fetch", async (_: string, options: RequestInit) => {
    sent.push(JSON.parse(String(options.body)));
    return new Response(JSON.stringify(answer.body), { status: answer.status });
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));

it("goes to the first field that is missing and sends nothing", async () => {
  render(<IncidentForm />);
  await press("Investigate");
  expect(document.activeElement).toBe(screen.getByLabelText("Logs"));
  expect(screen.getByLabelText("Logs").getAttribute("aria-invalid")).toBe("true");
  expect(sent).toEqual([]);
});

it("starts the example with the person's key and opens the investigation", async () => {
  render(<IncidentForm />);
  await userEvent.type(screen.getByLabelText("Groq API key"), KEY);
  await press("Fill in an example incident");
  await press("Investigate");
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ service: "checkout", calls: ["payments", "inventory"], groq_api_key: KEY });
  expect(router.push).toHaveBeenCalledWith("/run?run=a-run");
  expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain("gsk_");
});

it("asks for no key when the plan includes the model", async () => {
  render(<IncidentForm plan={{ plan: "pro", per_month: 100, used: 3, free: false, key_needed: false }} />);
  expect(screen.queryByLabelText("Groq API key")).toBeNull();
  expect(screen.getByText("3 of 100 investigations used this month.")).toBeTruthy();
  await press("Fill in an example incident");
  await press("Investigate");
  expect(sent[0]).not.toHaveProperty("groq_api_key");
  expect(router.push).toHaveBeenCalled();
});

it("reads a file into its field", async () => {
  const { container } = render(<IncidentForm />);
  const input = container.querySelector<HTMLInputElement>("input[type=file]");
  await userEvent.upload(input!, new File(["ERROR from a file"], "app.log", { type: "text/plain" }));
  expect(await screen.findByDisplayValue("ERROR from a file")).toBe(screen.getByLabelText("Logs"));
});

it("needs no key for the free first one, and offers a key once today's are taken", async () => {
  render(<IncidentForm plan={{ plan: "free", per_month: 10, used: 0, free: true, key_needed: false }} />);
  expect(screen.getByText(/Your first investigation is free/)).toBeTruthy();
  expect(screen.queryByLabelText("Groq API key")).toBeNull();
  answer = { status: 429, body: { type: "urn:incidentpilot:problem:free-taken" } };
  await press("Fill in an example incident");
  await press("Investigate");
  expect(screen.getByText(/free investigations are all taken/)).toBeTruthy();
  await userEvent.type(screen.getByLabelText("Groq API key"), KEY);
  answer = { status: 202, body: { run_id: "a-run" } };
  await press("Investigate");
  expect(sent[1]).toMatchObject({ groq_api_key: KEY });
});

it("keeps the part of a long file around its first error, and says so", async () => {
  const { container } = render(<IncidentForm />);
  const quiet = "INFO all is well\n".repeat(20000);
  const input = container.querySelector<HTMLInputElement>("input[type=file]");
  await userEvent.upload(input!, new File([`${quiet}ERROR it broke\n${quiet}`], "big.log", { type: "text/plain" }));
  expect(await screen.findByText(/big.log is long/)).toBeTruthy();
  const held = screen.getByLabelText<HTMLTextAreaElement>("Logs").value;
  expect(held).toContain("ERROR it broke");
  expect(held.length).toBeLessThanOrEqual(200000);
});

it("opens the optional part when something in it is wrong", async () => {
  render(<IncidentForm />);
  await press("Fill in an example incident");
  await userEvent.type(screen.getByLabelText("Services it calls"), ", a, b, c, d, e");
  await press("Investigate");
  expect(document.activeElement).toBe(screen.getByLabelText("Services it calls"));
  expect(screen.getByText("More that helps (optional)").closest("details")?.open).toBe(true);
});

it("shows a refused key at the key and keeps what was typed", async () => {
  answer = { status: 422, body: { type: "urn:incidentpilot:problem:key-refused" } };
  render(<IncidentForm />);
  await userEvent.type(screen.getByLabelText("Groq API key"), KEY);
  await press("Fill in an example incident");
  await press("Investigate");
  const key = screen.getByLabelText<HTMLInputElement>("Groq API key");
  expect(document.activeElement).toBe(key);
  expect(key.value).toBe(KEY);
  expect(screen.getByText(/Groq did not accept this key/)).toBeTruthy();
  expect(screen.getByLabelText<HTMLTextAreaElement>("Logs").value).toContain("fee_percent");
});
