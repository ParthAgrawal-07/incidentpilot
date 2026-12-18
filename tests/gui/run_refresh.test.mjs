// Run with node --test tests/gui/run_refresh.test.mjs. Delay the first response
// until after the terminal event, without needing a running server or a model.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../../src/incidentpilot/api/ui/app.js", import.meta.url), "utf8");

test("a late refresh cannot overwrite the final status", async () => {
  const nodes = new Map();
  const events = {};
  const timers = [];
  const drawn = [];
  let state = "running";
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  const context = {
    document: {
      addEventListener() {},
      getElementById(id) {
        if (!nodes.has(id)) nodes.set(id, { addEventListener() {} });
        return nodes.get(id);
      },
    },
    EventSource: class {
      addEventListener(name, cb) { events[name] = cb; }
      close() {}
    },
    setTimeout(callback) { timers.push(callback); return 1; },
    async fetch(url) {
      assert.ok(!url.endsWith(".md"), "closed markdown should not be fetched");
      const status = state;
      if (status === "running" && url.endsWith("/a")) await delayed;
      return { ok: true, json: () => ({ status }) };
    },
    drawn,
  };
  runInNewContext(script + '\ndrawRun = r => drawn.push(r.status); drawReport = () => {}; follow("a");', context);
  const stale = timers.shift()();
  state = "succeeded";
  events.end({ data: JSON.stringify({ status: state }) });
  await timers.shift()();
  release();
  await stale;
  assert.deepEqual(drawn, ["succeeded"]);
  assert.equal(nodes.get("live").textContent, "run ended (succeeded)");
});
