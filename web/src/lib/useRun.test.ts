import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { useRun } from "./useRun";

let stream: FakeStream;

class FakeStream extends EventTarget {
  onopen = () => {};
  onerror = () => {};
  close = vi.fn();
  constructor() {
    super();
    stream = this;
  }
  send(kind: string, data: string, lastEventId = "") {
    this.dispatchEvent(new MessageEvent(kind, { data, lastEventId }));
  }
}

const fetchMock = vi.fn<typeof fetch>();
function respond(status: string, complete: boolean) {
  fetchMock.mockResolvedValueOnce(Response.json({ status }))
    .mockResolvedValueOnce(Response.json({ complete }));
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("EventSource", FakeStream);
});

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("coalesces events during a slow read and fetches the final checkpoint once", async () => {
  const slow = Promise.withResolvers<Response>();
  fetchMock.mockReturnValueOnce(slow.promise).mockResolvedValueOnce(Response.json({ complete: false }));
  respond("succeeded", true);
  const { result } = renderHook(() => useRun("r"));
  act(() => {
    stream.onopen();
    stream.send("run_started", "broken", "1");
    const event = JSON.stringify({ kind: "run_started", at: "2026-01-01T00:00:00Z" });
    stream.send("run_started", event, "1");
    stream.send("run_started", event, "1");
    stream.send("end", "{}");
  });
  await advance(1000);
  expect(result.current.events).toHaveLength(1);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  slow.resolve(Response.json({ status: "running" }));
  await advance(500);
  expect(result.current.connection).toBe("ended");
  expect(result.current.report?.complete).toBe(true);
  expect(fetchMock).toHaveBeenCalledTimes(4);
});

it("recovers from a failed final read and never displays mismatched terminal snapshots", async () => {
  fetchMock.mockRejectedValueOnce(new TypeError()).mockRejectedValueOnce(new TypeError());
  respond("partial", false);
  respond("partial", true);
  const { result } = renderHook(() => useRun("r"));
  act(() => stream.send("end", "{}"));
  await advance(50);
  expect(result.current.connection).toBe("offline");
  await advance(500);
  expect(result.current.run).toBeNull();
  await advance(4000);
  expect(result.current.run?.status).toBe("partial");
  expect(result.current.connection).toBe("ended");
});

it("stops retrying missing runs even when the proxy returned HTML", async () => {
  fetchMock.mockResolvedValueOnce(new Response("<html/>", { status: 404 }))
    .mockResolvedValueOnce(Response.json({}));
  const { result } = renderHook(() => useRun("missing"));
  await advance(10000);
  expect(result.current.connection).toBe("missing");
  expect(stream.close).toHaveBeenCalled();
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("keeps the last report during an outage and cancels scheduled retries on unmount", async () => {
  respond("running", false);
  const { result, unmount } = renderHook(() => useRun("r"));
  act(() => stream.onopen());
  await advance(10);
  expect(result.current.connection).toBe("live");
  fetchMock.mockRejectedValueOnce(new TypeError()).mockRejectedValueOnce(new TypeError());
  act(() => stream.onerror());
  await advance(4100);
  expect(result.current.connection).toBe("offline");
  expect(result.current.run?.status).toBe("running");
  unmount();
  await advance(5000);
  expect(fetchMock).toHaveBeenCalledTimes(4);
});

it("asks a server that is down less and less often", async () => {
  fetchMock.mockRejectedValue(new TypeError());
  vi.spyOn(Math, "random").mockReturnValue(1);
  renderHook(() => useRun("r"));
  const pairs = async (ms: number) => {
    await advance(ms);
    return fetchMock.mock.calls.length / 2;
  };
  expect([await pairs(1), await pairs(4000), await pairs(4000), await pairs(4000)]).toEqual([1, 2, 2, 3]);
  await advance(16000 + 32000);
  expect([await pairs(59000), await pairs(1100)]).toEqual([5, 6]);
  vi.restoreAllMocks();
});
