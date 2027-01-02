import assert from "node:assert/strict";
import { test } from "node:test";
import { createWikiPages } from "./wiki-pages.ts";

/** A store whose requests the test answers by hand. */
function setup() {
  const requests = [];
  const world = { user: "me", time: 0 };
  const store = createWikiPages(
    () => new Promise((resolve, reject) => requests.push({ resolve, reject })), () => world.user, () => world.time,
  );
  store.subscribe(() => {});
  return { store, requests, world };
}
const settle = () => new Promise((resolve) => setImmediate(resolve));

test("all views share one request, and a fresh list is not loaded again", async () => {
  const { store, requests, world } = setup();
  assert.equal(store.getState().loading, true);
  store.ensure();
  store.ensure();
  requests[0].resolve(["a"]);
  await settle();
  assert.deepEqual(store.getState(), { pages: ["a"], loading: false, error: null });
  world.time = 30_000;
  store.ensure();
  assert.equal(requests.length, 1);
  world.time = 30_001;
  store.ensure();
  assert.equal(requests.length, 2);
  assert.deepEqual(store.getState().pages, ["a"], "the old list stays while the new one loads");
});

test("a change during a load is loaded after it", async () => {
  const { store, requests } = setup();
  store.ensure();
  store.refresh();
  store.refresh();
  requests[0].resolve(["old"]);
  await settle();
  assert.equal(requests.length, 2);
  requests[1].resolve(["new"]);
  await settle();
  assert.deepEqual(store.getState().pages, ["new"]);
  assert.equal(requests.length, 2);
});

test("a failed load keeps the list and is tried again by the next view", async () => {
  const { store, requests } = setup();
  store.ensure();
  requests[0].resolve(["a"]);
  await settle();
  store.refresh();
  requests[1].reject(new Error("offline"));
  await settle();
  assert.deepEqual(store.getState(), { pages: ["a"], loading: false, error: "offline" });
  store.ensure();
  requests[2].resolve(["b"]);
  await settle();
  assert.deepEqual(store.getState(), { pages: ["b"], loading: false, error: null });
});

test("nothing of one person is left for the next", async () => {
  const { store, requests, world } = setup();
  store.ensure();
  store.clear();
  world.user = "other";
  store.ensure();
  requests[0].resolve(["secret"]);
  await settle();
  assert.deepEqual(store.getState().pages, []);
  requests[1].resolve(["open"]);
  await settle();
  assert.deepEqual(store.getState().pages, ["open"]);
  world.user = "third"; // signed in by another tab
  store.ensure();
  assert.deepEqual(store.getState().pages, []);
});

test("an answer that arrives after a change of the account is dropped", async () => {
  const { store, requests, world } = setup();
  store.ensure();
  requests[0].resolve(["mine"]);
  await settle();
  store.refresh();
  world.user = "other"; // signed in by another tab
  requests[1].reject(new Error("offline"));
  await settle();
  assert.deepEqual(store.getState().pages, []);
  store.refresh();
  requests[2].resolve(["of other"]);
  world.user = "me";
  await settle();
  assert.deepEqual(store.getState().pages, []);
  requests[3].resolve(["mine again"]);
  await settle();
  assert.deepEqual(store.getState().pages, ["mine again"]);
});

test("without a view, a change only marks the list as old", async () => {
  const requests = [];
  const store = createWikiPages(async () => requests.push(1) && ["a"], () => "me", () => 0);
  await store.ensure();
  await store.refresh();
  assert.equal(requests.length, 1);
  await store.ensure();
  assert.equal(requests.length, 2);
});
