import assert from "node:assert/strict";
import { test } from "node:test";
import { checkDictionary, checkSource } from "./check-i18n.mjs";

const found = (code) => checkSource("sample.tsx", code).findings.map((f) => f.text);

const FAILS = {
  "text of an element": "const a = <p>Hello there</p>;",
  "text attribute": 'const a = <input placeholder="your name" />;',
  "both sides of a condition": 'const a = <b>{busy ? "Saving…" : "Save"}</b>;',
  "text beside a value": "const a = <b title={`${n} pages`} />;",
  "text after &&": 'const a = <b>{ok && "done"}</b>;',
  "browser dialog": 'confirm("delete it?");',
  "error state": 'setTagError("no tag");',
  "thrown error": 'throw new ApiError(0, "timed out");',
  "text property": 'const a = { label: "all pages" };',
  "sentence in a variable": 'let text = "Unknown person";',
  "Vietnamese in the code": 'let text = "đang lưu";',
  "own date format": "const a = new Date().toLocaleDateString();",
  "own Intl format": 'const a = new Intl.NumberFormat("en");',
  "text beside a code element": "const a = <p><code>x</code> is wrong</p>;",
};
const PASSES = {
  "translated text": 'const a = <p title={t("Close")}>{busy ? t("Saving…") : t("Save")}</p>;',
  "table outside a component": 'const a = { label: msg("Documents") };',
  "server message": 'const a = { message: serverMsg("File too large.") };',
  "icon": 'const a = <span className="material-symbols-outlined text-xs">close</span>;',
  "chosen icon": 'const a = <span className={`material-symbols-outlined ${c}`}>{on ? "check" : "content_copy"}</span>;',
  "code": "const a = <code>npm run build</code>;",
  "comparison": 'const a = <b>{key === "Enter" && t("Save")}</b>;',
  "class names": 'const a = <b className={on ? "font-bold" : "text-xs"} />;',
  "names": "const a = <b>Arkon · 5 MB</b>;",
  "symbols": "const a = <b>— · &nbsp; 12%</b>;",
  "type": 'type A = "Open" | "Closed";',
  "log output": 'console.error("Could not load");',
  "allowed line": 'const a = "Bearer x"; // i18n-ignore: HTTP header',
  "allowed line above": "const a = (\n  <p>\n    {/* i18n-ignore: example */}\n    Hello\n  </p>\n);",
};

for (const [name, code] of Object.entries(FAILS)) {
  test(`reports: ${name}`, () => assert.notEqual(found(code).length, 0));
}
for (const [name, code] of Object.entries(PASSES)) {
  test(`accepts: ${name}`, () => assert.deepEqual(found(code), []));
}

test("collects the keys that must be in a dictionary", () => {
  const { keys } = checkSource("sample.tsx", 'const a = <p>{t(one ? "{n} page" : "{n} pages", { n })}</p>;');
  assert.deepEqual(keys.map((k) => k.key), ["{n} page", "{n} pages"]);
});

test("reports errors in a dictionary", () => {
  assert.deepEqual(checkDictionary("a", '{\n"Save": "Lưu",\n"{n} pages": "{n} trang"\n}'), []);
  assert.equal(checkDictionary("a", '{\n"Save": " "\n}').length, 1);
  assert.equal(checkDictionary("a", '{\n"{n} pages": "{m} trang"\n}').length, 1);
  assert.equal(checkDictionary("a", '{\n"Save": "Lưu",\n"Save": "Ghi"\n}').length, 1);
});
