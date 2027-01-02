import assert from "node:assert/strict";
import { test } from "node:test";
import { runBulk } from "./bulk-run.ts";

const run = (items, send, options = {}) => runBulk(items, send, {
  owner: "me", onProgress: () => {}, shouldStop: () => false, currentUser: () => "me", ...options,
});
const error = (status, more) => Object.assign(new Error(`E${status}`), { status, ...more });
const outcomes = (results) => results.map((r) => r.outcome);

test("one request at a time, and an error does not stop the others", async () => {
  let active = 0, peak = 0;
  const progress = [];
  const results = await run([1, 2, 3, 4], async (n) => {
    peak = Math.max(peak, ++active);
    await new Promise((resolve) => setImmediate(resolve));
    active -= 1;
    if (n === 2) throw error(403);
    if (n === 3) throw error(404);
  }, { onProgress: (n) => progress.push(n) });
  assert.equal(peak, 1);
  assert.deepEqual(progress, [1, 2, 3, 4]);
  assert.deepEqual(outcomes(results), ["done", "failed", "failed", "done"]);
  assert.deepEqual([results[1].status, results[1].error, results[2].status], [403, "E403", 404]);
});

test("a lost session or connection ends the run", async () => {
  for (const [failure, outcome] of [[error(401), "failed"], [error(0), "unknown"], [error(502), "unknown"], [error(503), "unknown"]]) {
    const sent = [];
    const results = await run([1, 2, 3], async (n) => { sent.push(n); if (n === 2) throw failure; });
    assert.deepEqual(sent, [1, 2]);
    assert.deepEqual(outcomes(results), ["done", outcome, "not_started"]);
  }
});

test("a slow or broken answer is unknown, and the run goes on", async () => {
  for (const failure of [error(0, { timedOut: true }), error(504), new TypeError("terminated")]) {
    const results = await run([1, 2], async (n) => { if (n === 1) throw failure; });
    assert.deepEqual(outcomes(results), ["unknown", "done"]);
  }
});

test("Stop finishes the current item only", async () => {
  let stop = false;
  const results = await run([1, 2, 3], async () => { stop = true; }, { shouldStop: () => stop });
  assert.deepEqual(outcomes(results), ["done", "not_started", "not_started"]);
});

test("nothing is sent in the name of another person", async () => {
  let user = "me";
  const sent = [];
  const results = await run([1, 2, 3], async (n) => { sent.push(n); user = "other"; }, { currentUser: () => user });
  assert.deepEqual(sent, [1]);
  assert.deepEqual(outcomes(results), ["done", "not_started", "not_started"]);
  const later = await run([1], async () => assert.fail("sent"), { currentUser: () => "other" });
  assert.deepEqual(outcomes(later), ["not_started"]);
});
