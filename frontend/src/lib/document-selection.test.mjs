import assert from "node:assert/strict";
import { test } from "node:test";
import { NOTHING_SELECTED, pageState, refreshed, selectionOf, withRows, without } from "./document-selection.ts";

const row = (id, can_edit = true, status = "ready") => ({ id, title: `T${id}`, status, can_edit, other: 1 });
const ids = (selection) => [...selection.keys()].join("");

test("the page checkbox ticks only what the person may change", () => {
  const rows = [row("a"), row("b", false), row("c")];
  assert.equal(pageState(NOTHING_SELECTED, rows), "none");
  const one = withRows(NOTHING_SELECTED, [rows[0]], true);
  assert.equal(pageState(one, rows), "some");
  const all = withRows(one, rows, true);
  assert.equal(ids(all), "ac");
  assert.equal(pageState(all, rows), "all");
  assert.deepEqual(all.get("a"), { id: "a", title: "Ta", status: "ready" });
  assert.equal(pageState(NOTHING_SELECTED, [rows[1]]), "none");
});

test("documents of other pages stay ticked", () => {
  const both = withRows(withRows(NOTHING_SELECTED, [row("a")], true), [row("b")], true);
  assert.equal(ids(withRows(both, [row("b")], false)), "a");
  assert.equal(ids(without(both, ["a", "x"])), "b");
  assert.equal(ids(selectionOf([row("x"), row("y")])), "xy");
});

test("new data updates the rows on the screen", () => {
  const selection = withRows(NOTHING_SELECTED, [row("a", true, "error"), row("b"), row("c")], true);
  assert.equal(refreshed(selection, [row("a", true, "error"), row("z")]), selection, "no change, no new object");
  const next = refreshed(selection, [row("a", true, "pending"), row("b", false)]);
  assert.equal(ids(next), "ac");
  assert.equal(next.get("a").status, "pending");
});
