import assert from "node:assert/strict";
import { test } from "node:test";
import { errorDetail, parseLanguage, serverTranslator, translate, validationMessages } from "./core.ts";

test("Vietnamese is the default", () => {
  assert.equal(parseLanguage("en"), "en");
  for (const value of ["vi", undefined, null, "", "EN", "fr", "__proto__"]) assert.equal(parseLanguage(value), "vi");
});

test("texts, values and contexts", () => {
  const vi = { "{n} pages": "{n} trang", "Open||status": "Đang mở", Open: "Mở" };
  assert.equal(translate("vi", vi, "{n} pages", { n: 0 }), "0 trang");
  assert.equal(translate("en", vi, "{n} pages", { n: 3 }), "3 pages");
  assert.equal(translate("vi", vi, "Open||status"), "Đang mở");
  assert.equal(translate("en", vi, "Open||status"), "Open");
  assert.equal(translate("vi", vi, "Missing"), "Missing");
  assert.equal(translate("vi", vi, "constructor"), "constructor");
  // Values are inserted literally
  assert.equal(translate("vi", vi, "{n} pages", { n: "$& {n}" }), "$& {n} trang");
});

const tr = serverTranslator({
  Done: "Xong",
  "Error: {0}": "Lỗi: {0}",
  "{0} not found": "Không tìm thấy {0}",
  "Page {0} not found": "Không tìm thấy trang {0}",
  "{0} of {1} pages (a+b)": "{0}/{1} trang (a+b)",
  "Error: {0} parts failed": "Lỗi: {0} phần bị lỗi",
});

test("server messages", () => {
  assert.equal(tr("Done"), "Xong");
  assert.equal(tr("Page x not found"), "Không tìm thấy trang x");
  assert.equal(tr("3 of 9 pages (a+b)"), "3/9 trang (a+b)");
  assert.equal(tr("Error: 3 of 9 pages (a+b)"), "Lỗi: 3/9 trang (a+b)");
  assert.equal(tr("Error: 2 parts failed"), "Lỗi: 2 phần bị lỗi");
  assert.equal(tr("Error: line one\nline two"), "Lỗi: line one\nline two");
  assert.equal(tr("Something else"), "Something else");
  assert.equal(tr("constructor"), "constructor");
});

test("values that people wrote are not translated", () => {
  assert.equal(tr("Done not found"), "Không tìm thấy Done");
  assert.equal(tr("Page $& {0} not found"), "Không tìm thấy trang $& {0}");
});

test("reasons of a refused request", () => {
  assert.equal(errorDetail({ detail: "No" }), "No");
  assert.equal(errorDetail({ detail: { message: "Conflict", conflicts: [] } }), "Conflict");
  for (const data of [null, "x", {}, { detail: [] }, { detail: "" }, { detail: {} }]) {
    assert.equal(errorDetail(data), null);
  }
  const refused = { detail: [{ msg: "Value error, Too short" }, { msg: "Field required" }, {}] };
  assert.deepEqual(validationMessages(refused), ["Too short", "Field required"]);
  assert.deepEqual(validationMessages({ detail: "No" }), []);
});
