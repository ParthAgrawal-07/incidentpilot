import { expect, it } from "vitest";

import { operator, siteAddress } from "./operator";

const ALL = { SITE_OPERATOR: "Ada Ltd", CONTACT_EMAIL: "hi@example.org", LEGAL_APPROVED_ON: "2027-01-31" };

it("names nobody until everything is set", () => {
  expect(operator(ALL)).toEqual({ name: "Ada Ltd", email: "hi@example.org", since: "2027-01-31" });
  for (const name of Object.keys(ALL)) expect(operator({ ...ALL, [name]: " " })).toBeNull();
  expect(operator({ ...ALL, LEGAL_APPROVED_ON: "soon" })).toBeNull();
});

it("knows its own address", () => {
  expect(siteAddress({ SITE_ADDRESS: "https://pilot.example" }).host).toBe("pilot.example");
  expect(siteAddress({ VERCEL_PROJECT_PRODUCTION_URL: "pilot.vercel.app" }).href).toBe("https://pilot.vercel.app/");
  expect(siteAddress({ SITE_ADDRESS: "not an address" }).host).toBe("localhost:3000");
});
