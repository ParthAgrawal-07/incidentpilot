import { expect, it } from "vitest";

import { backoff } from "./backoff";

it("waits longer after each failure, up to a limit, and never the same for everyone", () => {
  const longest = [1, 2, 3, 4, 99].map((failures) => backoff(failures, 4000, 30000, () => 1));
  expect(longest).toEqual([4000, 8000, 16000, 30000, 30000]);
  expect(backoff(1, 4000, 30000, () => 0)).toBe(2000);
  expect(backoff(0, 4000, 30000, () => 1)).toBe(4000);
});
