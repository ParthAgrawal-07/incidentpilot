import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { useDebounced } from "./useDebounced";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it("waits for a pause, and then has only the last value", () => {
  const seen: string[] = [];
  const { rerender } = renderHook(
    ({ value }) => {
      seen.push(useDebounced(value, 200));
    },
    { initialProps: { value: "" } },
  );
  for (const value of ["o", "or", "ord"]) {
    rerender({ value });
    act(() => vi.advanceTimersByTime(150));
  }
  expect(new Set(seen)).toEqual(new Set([""]));
  act(() => vi.advanceTimersByTime(50));
  expect(seen.at(-1)).toBe("ord");
  expect(seen).not.toContain("or");
});

it("clears at once and does not bring the old value back", () => {
  const { result, rerender } = renderHook(({ value }) => useDebounced(value, 200), {
    initialProps: { value: "orders" },
  });
  rerender({ value: "" });
  expect(result.current).toBe("");
  act(() => vi.advanceTimersByTime(1));
  rerender({ value: "p" });
  expect(result.current).toBe("");
});
