import { describe, expect, it } from "vitest";

import { fit, body, check, EMPTY, example, MOST, refused, type Incident } from "./incident";

const KEY = `gsk_${"Abc123".repeat(8)}`;
const good: Incident = { ...example(new Date("2027-01-02T10:00:30Z")), key: KEY };

describe("the form for your own incident", () => {
  it("accepts the example once there is a key", () => {
    expect(check({ ...good, key: "" })).toEqual({ key: "Add a Groq key. It pays for the reading." });
    expect(check(good)).toEqual({});
  });

  it("says what is missing, field by field", () => {
    expect(Object.keys(check(EMPTY)).sort()).toEqual(["key", "logs", "service", "started", "title"]);
    expect(check({ ...good, logs: "", metrics: "t,a\n1,2" })).toEqual({});
    expect(check({ ...good, logs: "x".repeat(MOST.logs + 1) }).logs).toContain("200,000");
    expect(check({ ...good, calls: "a,b,c,d,e,f,g" }).calls).toContain("6");
    expect(check({ ...good, key: "sk-other" }).key).toContain("gsk_");
  });

  it("sends the start with its time zone and the services as a list", () => {
    const sent = body({ ...good, calls: " payments , ,stock" });
    expect(sent.started_at).toBe("2027-01-02T09:40:00.000Z");
    expect(sent.calls).toEqual(["payments", "stock"]);
    expect(sent.groq_api_key).toBe(KEY);
  });

  it("puts a refusal at its field, or says it once", () => {
    expect(refused(422, "key-refused", []).wrong.key).toContain("Groq did not accept");
    expect(refused(422, "wrong-start", []).wrong.started).toContain("60 days");
    expect(refused(422, "invalid-request", ["started_at", "body"]).wrong).toEqual({ started: "Check this." });
    expect(refused(409, "incident-running", []).text).toContain("still running");
    expect(refused(0, "offline", []).text).toContain("connection");
  });
});

it("fits a long text in whole lines, around its first error or at its end", () => {
  const lines = Array.from({ length: 100 }, (_, n) => `line ${n} fine`);
  expect(fit("short", 10)).toEqual({ text: "short", cut: false });
  expect(fit(lines.join("\n"), 60).text.split("\n").at(-1)).toBe("line 99 fine");
  const broken = [...lines.slice(0, 50), "ERROR here", ...lines.slice(50)].join("\n");
  const { text, cut } = fit(broken, 80);
  expect(cut).toBe(true);
  expect(text).toContain("ERROR here\n");
  expect(broken.split("\n")).toEqual(expect.arrayContaining(text.trimEnd().split("\n")));
  expect(fit("x".repeat(50), 20).text).toHaveLength(20);
});
