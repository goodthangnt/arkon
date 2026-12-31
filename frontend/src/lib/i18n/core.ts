/** Language logic without imports, so that `node --test` can load it directly. */

export type Language = "vi" | "en";
export type Values = Record<string, string | number>;
/** Vietnamese texts by their English text. */
export type Dictionary = Record<string, string>;

export const DEFAULT_LANGUAGE: Language = "vi";
export const LANGUAGE_COOKIE = "arkon_lang";
export const LOCALES: Record<Language, string> = { vi: "vi-VN", en: "en-GB" };

export const parseLanguage = (value: unknown): Language =>
  value === "en" ? "en" : DEFAULT_LANGUAGE;

const lookup = (dictionary: Dictionary, key: string) =>
  Object.hasOwn(dictionary, key) ? dictionary[key] : undefined;

/** A key may end in "||context" when one English text needs two translations. */
export function findText(language: Language, vi: Dictionary, key: string): string {
  const english = key.split("||")[0];
  return language === "vi" ? (lookup(vi, key) ?? english) : english;
}

export function translate(language: Language, vi: Dictionary, key: string, values?: Values): string {
  return findText(language, vi, key).replace(/\{(\w+)\}/g, (hole, name) =>
    values && Object.hasOwn(values, name) ? String(values[name]) : hole);
}

/** Marks an English text that is translated with the server messages when it is shown. */
export const serverMsg = (text: string): string => text;

/** Server messages whose value is itself a server message. */
export const WRAPPERS: ReadonlySet<string> = new Set([
  "Error: {0}",
  "{0} of {1} parts of the document could not be extracted ({2}). Retry processes only the missing parts.",
  "{0} of {1} wiki pages could not be written ({2}). Retry writes only the missing pages.",
  "The AI returned an unreadable compilation plan {0} times ({1}). Retry keeps the extracted content and only makes the plan again.",
  "A document kept word for word could not be indexed: {0}",
  "The branch could not be merged: {0}",
  "Provider init failed: {0}",
  "Embedding API failed: {0}",
  "LLM provider unavailable: {0}",
  "LLM call failed: {0}",
  "Embedding lookup failed: {0}",
  "The model '{0}' cannot write the wiki: {1}",
  "The model '{0}' cannot read images: {1}",
  "{0} {1} match(es) found in content",
]);

/**
 * Translates messages that the server has already filled with values. The keys are
 * templates such as "{0} of {1} pages". Unknown text is returned unchanged.
 */
export function serverTranslator(vi: Dictionary): (message: string) => string {
  const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const rules = Object.entries(vi)
    .filter(([key]) => key.includes("{0}"))
    .map(([key, text]) => {
      const parts = key.split(/\{\d+\}/);
      return {
        key,
        text,
        size: parts.join("").length,
        pattern: new RegExp(`^${parts.map(escape).join("([\\s\\S]*?)")}$`),
      };
    })
    // The most specific template wins
    .sort((a, b) => b.size - a.size);
  const wrappers = rules.filter((rule) => WRAPPERS.has(rule.key));

  // Values can be titles or names, which must stay as people wrote them
  const fill = (text: string, values: string[]) =>
    text.replace(/\{(\d+)\}/g, (hole, i) => values[Number(i)] ?? hole);

  return function tr(message: string): string {
    const exact = lookup(vi, message);
    if (exact !== undefined) return exact;
    // First look inside a wrapper, or "{0} of {1}" would take its beginning as a value
    for (const { pattern, text } of wrappers) {
      const inner = pattern.exec(message)?.slice(1);
      const translated = inner?.map(tr);
      if (translated?.some((value, i) => value !== inner?.[i])) return fill(text, translated);
    }
    for (const { pattern, text } of rules) {
      const match = pattern.exec(message);
      if (match) return fill(text, match.slice(1));
    }
    return message;
  };
}

/** A readable message for a refused request, taken from the body the server sent. */
export function errorDetail(data: unknown): string | null {
  const detail = (data as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail || null;
  const message = (detail as { message?: unknown } | null | undefined)?.message;
  return typeof message === "string" && message ? message : null;
}

/** The messages of a FastAPI validation error, or an empty list. */
export function validationMessages(data: unknown): string[] {
  const detail = (data as { detail?: unknown } | null)?.detail;
  if (!Array.isArray(detail)) return [];
  return detail
    .map((entry) => (entry as { msg?: unknown } | null)?.msg)
    .filter((msg): msg is string => typeof msg === "string")
    .map((msg) => msg.replace(/^Value error, /, ""));
}
