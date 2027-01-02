import assert from "node:assert/strict";
import { test } from "node:test";
import { webAddress } from "./web-address.ts";

test("only web pages are opened", () => {
  for (const url of ["https://example.org/a?b", "HTTP://example.org"]) assert.equal(webAddress(url), url);
  for (const url of ["javascript:alert(1)", " javascript:alert(1)//http://", "data:text/html,x", "//example.org", "", null, undefined]) {
    assert.equal(webAddress(url), null);
  }
});
