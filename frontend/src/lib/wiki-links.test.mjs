import assert from "node:assert/strict";
import { test } from "node:test";
import { hasRestrictedLinks, hideRestrictedLinks, preprocessWikilinks } from "./wiki-links.ts";

test("a link to a hidden page becomes a mark without its token", () => {
  const text = "See [[restricted/a1b2c3]], [[concept/price|the price]] and [[topic/tv]].";
  assert.equal(
    preprocessWikilinks(text),
    "See […](/wiki/restricted/), [the price](/wiki/concept/price) and [topic/tv](/wiki/topic/tv).",
  );
  assert.equal(hideRestrictedLinks("A [[restricted/a1]] B"), "A … B");
});

test("the check gives the same answer every time", () => {
  for (let i = 0; i < 3; i++) {
    assert.equal(hasRestrictedLinks("x [[restricted/a1]]"), true);
    assert.equal(hasRestrictedLinks("x [[concept/restricted]]"), false);
  }
});

test("the text of a link may contain brackets", () => {
  assert.equal(
    preprocessWikilinks("[[concept/price|Prices [2027] of TV]] and [[topic/tv|TV]]"),
    "[Prices [2027] of TV](/wiki/concept/price) and [TV](/wiki/topic/tv)",
  );
});
