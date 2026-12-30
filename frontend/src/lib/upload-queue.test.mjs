import assert from "node:assert/strict";
import { test } from "node:test";
import { createUploadQueue as createQueue, needsKnowledgeType, validateFile } from "./upload-queue.ts";

const SETTINGS = { typeId: "t1", departmentIds: ["d1"], scopeType: "global", scopeId: "", keepVerbatim: true };
const createUploadQueue = (send, currentUser = () => "user-1") => createQueue(send, currentUser);
const files = (n) => Array.from({ length: n }, (_, i) => new File(["x"], `f${i}.txt`, { lastModified: i }));
const fail = (status) => Object.assign(new Error(`HTTP ${status}`), { status });
const statuses = (queue) => queue.getState().items.map((i) => i.status);

test("200 files go out one at a time with the same settings", async () => {
  let active = 0, peak = 0;
  const sent = [];
  const queue = createUploadQueue(async (item, settings) => {
    peak = Math.max(peak, ++active);
    await new Promise((resolve) => setImmediate(resolve));
    active -= 1;
    sent.push([item.id, settings]);
  });
  queue.add(files(200));
  assert.equal(await queue.start(SETTINGS), true);
  assert.equal(peak, 1);
  assert.equal(new Set(sent.map(([id]) => id)).size, 200);
  assert.ok(sent.every(([, settings]) => settings === SETTINGS));
  assert.deepEqual(queue.getState().items, []);
  assert.equal(queue.getState().uploadedCount, 200);
});

test("two files need a knowledge type, one does not", async () => {
  assert.equal(needsKnowledgeType(1, ""), false);
  assert.equal(needsKnowledgeType(2, ""), true);
  assert.equal(needsKnowledgeType(2, "t1"), false);
  let calls = 0;
  const queue = createUploadQueue(async () => { calls += 1; });
  queue.add(files(2));
  assert.equal(await queue.start({ ...SETTINGS, typeId: "" }), false);
  assert.equal(calls, 0);
  queue.remove(queue.getState().items[0].id);
  assert.equal(await queue.start({ ...SETTINGS, typeId: "" }), true);
  assert.equal(calls, 1);
});

test("a failure does not stop the others, and a retry sends only it with the same id", async () => {
  const sent = [];
  let broken = true;
  const queue = createUploadQueue(async (item) => {
    sent.push(item.id);
    if (broken && item.file.name === "f1.txt") throw fail(500);
  });
  queue.add(files(3));
  const failedId = queue.getState().items[1].id;
  assert.equal(await queue.start(SETTINGS), false);
  assert.deepEqual(statuses(queue), ["done", "failed", "done"]);
  assert.equal(queue.getState().items[1].error, "HTTP 500");
  broken = false;
  assert.equal(await queue.start(SETTINGS), true);
  assert.deepEqual(sent.slice(3), [failedId]);
});

for (const status of [401, 403]) {
  test(`${status} leaves the remaining files queued`, async () => {
    const queue = createUploadQueue(async () => { throw fail(status); });
    queue.add(files(3));
    assert.equal(await queue.start(SETTINGS), false);
    assert.deepEqual(statuses(queue), ["failed", "queued", "queued"]);
    assert.equal(queue.getState().running, false);
  });
}

test("the same file is listed once", () => {
  const queue = createUploadQueue(async () => {});
  queue.add(files(2));
  assert.deepEqual(queue.add(files(3)), ["f0.txt", "f1.txt"]);
  assert.equal(queue.getState().items.length, 3);
});

test("a running list cannot be edited or started twice, and reset stops it", async () => {
  let release;
  let calls = 0;
  const queue = createUploadQueue(() => { calls += 1; return new Promise((resolve) => { release = resolve; }); });
  queue.add(files(2));
  const running = queue.start(SETTINGS);
  queue.remove(queue.getState().items[0].id);
  queue.add(files(3));
  assert.equal(queue.getState().items.length, 2);
  assert.equal(await queue.start(SETTINGS), false);
  queue.reset();
  release();
  assert.equal(await running, false);
  assert.equal(calls, 1);
  assert.deepEqual(queue.getState().items, []);
});

test("stop finishes the current file and keeps the rest for later", async () => {
  const sent = [];
  const queue = createUploadQueue(async (item) => {
    sent.push(item.file.name);
    if (sent.length === 1) queue.stop();
  });
  queue.add(files(3));
  assert.equal(await queue.start(SETTINGS), false);
  assert.deepEqual(statuses(queue), ["done", "queued", "queued"]);
  assert.equal(queue.getState().stopping, false);
  assert.equal(await queue.start(SETTINGS), true);
  assert.deepEqual(sent, ["f0.txt", "f1.txt", "f2.txt"]);
});

test("a list never continues under another account, not even on retry", async () => {
  let user = "user-1";
  const sent = [];
  const queue = createUploadQueue(async (item) => {
    sent.push(item.file.name);
    if (sent.length === 1) user = "user-2";
  }, () => user);
  queue.add(files(3));
  assert.equal(await queue.start(SETTINGS), false);
  assert.equal(await queue.start(SETTINGS), false);
  assert.deepEqual(sent, ["f0.txt"]);
  assert.deepEqual(statuses(queue), ["done", "failed", "queued"]);
  user = "user-1";
  assert.equal(await queue.start(SETTINGS), true);
  assert.equal(sent.length, 3);
  user = "user-2";
  queue.add(files(1));
  assert.equal(await queue.start(SETTINGS), true);
});

test("files belong to the account that picked them", async () => {
  let user = "user-1";
  let calls = 0;
  const queue = createUploadQueue(async () => { calls += 1; }, () => user);
  queue.add(files(1));
  user = "user-2";
  assert.equal(await queue.start(SETTINGS), false);
  assert.equal(calls, 0);
  assert.match(queue.getState().items[0].error, /Another account/);
  queue.reset();
  queue.add(files(1));
  assert.equal(await queue.start(SETTINGS), true);
});

test("removing the last unfinished file empties the list", async () => {
  const queue = createUploadQueue(async (item) => { if (item.file.name === "f1.txt") throw fail(500); });
  queue.add(files(2));
  await queue.start(SETTINGS);
  queue.remove(queue.getState().items[1].id);
  assert.deepEqual(queue.getState().items, []);
  assert.equal(queue.getState().settings, null);
});

test("only supported files up to 50 MB are accepted", () => {
  const limit = 50 * 1024 * 1024;
  assert.equal(validateFile({ name: "A.PDF", type: "", size: limit }), null);
  assert.match(validateFile({ name: "a.pdf", type: "", size: limit + 1 }), /50 MB/);
  assert.match(validateFile({ name: "a.exe", type: "", size: 1 }), /Unsupported file type ".exe"/);
  assert.equal(validateFile({ name: "notes", type: "text/plain", size: 1 }), null);
});
