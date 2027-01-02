/**
 * Finds interface texts that are not translated and errors in the dictionaries.
 *
 *   node scripts/check-i18n.mjs [path ...]     default: src
 *
 * A comment "i18n-ignore: <reason>" on the same line or the line above allows a text.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const DICTIONARIES = path.join(ROOT, "src/lib/i18n/vi");
const UI_FILES = ["common", "chat", "admin", "wiki", "wiki-pages", "skills", "knowledge", "settings"];

const TRANSLATORS = new Set(["t", "rich", "msg", "currentText"]);
/** Calls whose text is translated elsewhere: server messages and fixed values. */
const OTHER_MARKERS = new Set(["serverMsg", "serverText", "eventText", "label"]);
const TEXT_ATTRIBUTES = new Set(["title", "description", "placeholder", "alt", "label", "aria-label"]);
const TEXT_PROPERTIES = new Set(["label", "title", "description", "hint", "message"]);
/** The same in both languages. */
const NAMES = /\b(Arkon|OmniRoute|Wiki|Claude|MCP|API|AI|KB|MB|GB|URL|ID)\b/g;

const hasWords = (text) => /\p{L}/u.test(text.replace(/&#?\w+;/g, " ").replace(NAMES, " "));
const isSentence = (text) => /^[A-Z][a-z]+( |$)/.test(text) && hasWords(text);
const isVietnamese = (text) => /[À-ỹĐđ]/.test(text);
const COMPARISONS = new Set([
  ts.SyntaxKind.EqualsEqualsEqualsToken, ts.SyntaxKind.ExclamationEqualsEqualsToken,
  ts.SyntaxKind.EqualsEqualsToken, ts.SyntaxKind.ExclamationEqualsToken,
]);

const nameOf = (node) =>
  ts.isIdentifier(node) ? node.text : ts.isPropertyAccessExpression(node) ? node.name.text : "";

/** The text of a literal, with {} for values, or null for other nodes. */
function literalText(node) {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return node.text;
  if (ts.isTemplateExpression(node)) {
    return node.head.text + node.templateSpans.map((span) => `{}${span.literal.text}`).join("");
  }
  return null;
}

/** The outermost expression that has this literal as one of its possible values. */
function outermostValue(node) {
  for (;;) {
    const parent = node.parent;
    const operator = ts.isBinaryExpression(parent) ? parent.operatorToken.kind : null;
    const passes =
      ts.isParenthesizedExpression(parent) || ts.isAsExpression(parent) || ts.isNonNullExpression(parent) ||
      (ts.isConditionalExpression(parent) && parent.condition !== node) ||
      operator === ts.SyntaxKind.BarBarToken ||
      operator === ts.SyntaxKind.QuestionQuestionToken ||
      operator === ts.SyntaxKind.PlusToken ||
      (operator === ts.SyntaxKind.AmpersandAmpersandToken && parent.right === node);
    if (!passes) return node;
    node = parent;
  }
}

/** Icon names, code and key names are not texts. */
function isInsideCode(node) {
  for (let n = node.parent; n; n = n.parent) {
    if (!ts.isJsxElement(n)) continue;
    const opening = n.openingElement;
    if (["code", "kbd", "style"].includes(opening.tagName.getText())) return true;
    const isIcon = opening.attributes.properties.some(
      (a) => ts.isJsxAttribute(a) && a.name.getText() === "className" &&
        a.initializer?.getText().includes("material-symbols-outlined"));
    if (isIcon) return true;
  }
  return false;
}

/** All findings in one source text, and the literals and translation keys it uses. */
export function checkSource(file, code) {
  const source = ts.createSourceFile(file, code, ts.ScriptTarget.Latest, true,
    file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const lines = code.split("\n");
  const findings = [];
  const literals = new Set();
  const keys = [];
  const isI18nModule = file.replaceAll("\\", "/").includes("lib/i18n/");

  const lineOf = (node) => {
    let start = node.getStart(source);
    if (ts.isJsxText(node)) start = node.pos + Math.max(0, node.text.search(/\S/));
    return source.getLineAndCharacterOfPosition(start).line;
  };
  const report = (node, text) => {
    const line = lineOf(node);
    if ([lines[line], lines[line - 1]].some((l) => l?.includes("i18n-ignore:"))) return;
    findings.push({ line: line + 1, text: text.trim().replace(/\s+/g, " ").slice(0, 100) });
  };

  const checkLiteral = (node, text) => {
    literals.add(text);
    if (isI18nModule && /\{\d\}/.test(text)) return; // template of a server message
    const parent = node.parent;
    if (ts.isImportDeclaration(parent) || ts.isExportDeclaration(parent) || ts.isLiteralTypeNode(parent) ||
        ts.isExternalModuleReference(parent) || ts.isCaseClause(parent) || ts.isElementAccessExpression(parent)) return;
    if (parent.name === node) return; // property name
    if (ts.isBinaryExpression(parent) && COMPARISONS.has(parent.operatorToken.kind)) return;

    const value = outermostValue(node);
    const owner = value.parent;
    if (ts.isCallExpression(owner) && owner.expression !== value) {
      const called = nameOf(owner.expression);
      if (TRANSLATORS.has(called) && owner.arguments[0] === value) {
        keys.push({ line: lineOf(node) + 1, key: text });
        return;
      }
      if (OTHER_MARKERS.has(called)) return;
      if (ts.isPropertyAccessExpression(owner.expression) && owner.expression.expression.getText() === "console") return;
    }
    if (isInsideCode(node)) return;

    const isShown =
      (ts.isJsxAttribute(owner) && TEXT_ATTRIBUTES.has(owner.name.getText())) ||
      (ts.isJsxExpression(owner) &&
        (ts.isJsxAttribute(owner.parent) ? TEXT_ATTRIBUTES.has(owner.parent.name.getText()) : true)) ||
      (ts.isCallExpression(owner) && /^(confirm|alert|set\w*Error)$/.test(nameOf(owner.expression))) ||
      (ts.isNewExpression(owner) && /Error$/.test(nameOf(owner.expression))) ||
      (ts.isPropertyAssignment(owner) && TEXT_PROPERTIES.has(owner.name.getText()));
    if ((isShown && hasWords(text)) || isSentence(text) || isVietnamese(text)) report(node, text);
  };

  const visit = (node) => {
    if (ts.isJsxText(node)) {
      if (hasWords(node.text) && !isInsideCode(node)) report(node, node.text);
    } else {
      const text = literalText(node);
      if (text !== null) checkLiteral(node, text);
    }
    if (!isI18nModule && ts.isPropertyAccessExpression(node) &&
        (/^toLocale(Date|Time)?String$/.test(node.name.text) || node.expression.getText() === "Intl")) {
      report(node, `${node.getText()}: use the formats of useI18n()`);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return { findings, literals, keys };
}

const holes = (text) => [...new Set(text.match(/\{\w+\}/g) ?? [])].sort().join();

/** Errors in one flat dictionary; `raw` is the JSON text, which may repeat a key. */
export function checkDictionary(name, raw) {
  const findings = [];
  const seen = new Set();
  for (const [, key] of raw.matchAll(/^\s*("(?:[^"\\]|\\.)*")\s*:/gm)) {
    if (seen.has(key)) findings.push(`${name}: ${key} is there twice`);
    seen.add(key);
  }
  for (const [key, text] of Object.entries(JSON.parse(raw))) {
    if (typeof text !== "string" || !text.trim()) findings.push(`${name}: no translation for "${key}"`);
    else if (holes(key) !== holes(text)) findings.push(`${name}: placeholders differ in "${key}"`);
  }
  return findings;
}

/** The dictionaries inside a nested file such as events.json. */
function flatParts(name, value) {
  if (Object.values(value).some((v) => typeof v === "string")) return [[name, value]];
  return Object.entries(value).flatMap(([key, v]) => flatParts(`${name} ${key}`, v));
}

function sourceFiles(target) {
  if (fs.statSync(target).isFile()) return [target];
  return fs.readdirSync(target, { recursive: true })
    .map((name) => path.join(target, name))
    .filter((name) => /\.tsx?$/.test(name) && !name.endsWith(".d.ts"));
}

export function run(targets) {
  const out = [];
  const owners = new Map();
  const read = (name) => fs.readFileSync(path.join(DICTIONARIES, `${name}.json`), "utf8");

  for (const name of UI_FILES) {
    const raw = read(name);
    out.push(...checkDictionary(`${name}.json`, raw));
    for (const key of Object.keys(JSON.parse(raw))) {
      if (owners.has(key)) out.push(`${name}.json: "${key}" is also in ${owners.get(key)}.json`);
      owners.set(key, name);
    }
  }
  // Whether these two are complete is checked by tests/test_server_messages.py
  for (const name of ["server", "events"]) {
    for (const [part, texts] of flatParts(`${name}.json`, JSON.parse(read(name)))) {
      out.push(...checkDictionary(part, JSON.stringify(texts, null, 1)));
    }
  }
  for (const [group, values] of Object.entries(JSON.parse(read("labels")))) {
    for (const [value, names] of Object.entries(values)) {
      if (!names.vi || !names.en) out.push(`labels.json: ${group} ${value} needs "vi" and "en"`);
    }
  }

  const literals = new Set();
  const files = (targets.length ? targets : ["src"]).flatMap((t) => sourceFiles(path.resolve(ROOT, t)));
  for (const file of new Set(files)) {
    const result = checkSource(file, fs.readFileSync(file, "utf8"));
    const shown = path.relative(ROOT, file);
    result.literals.forEach((text) => literals.add(text));
    out.push(...result.findings.map((f) => `${shown}:${f.line} not translated: ${f.text}`));
    out.push(...result.keys.filter(({ key }) => !owners.has(key))
      .map(({ line, key }) => `${shown}:${line} not in a dictionary: ${key}`));
  }
  if (!targets.length) {
    for (const [key, name] of owners) if (!literals.has(key)) out.push(`${name}.json: "${key}" is not used`);
  }
  return out;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const findings = run(process.argv.slice(2));
  findings.forEach((line) => console.log(line));
  console.log(findings.length ? `${findings.length} findings` : "All interface texts are translated.");
  process.exitCode = findings.length ? 1 : 0;
}
