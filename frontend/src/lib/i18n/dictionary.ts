import admin from "./vi/admin.json";
import chat from "./vi/chat.json";
import common from "./vi/common.json";
import events from "./vi/events.json";
import knowledge from "./vi/knowledge.json";
import labels from "./vi/labels.json";
import server from "./vi/server.json";
import settings from "./vi/settings.json";
import skills from "./vi/skills.json";
import wiki from "./vi/wiki.json";
import wikiPages from "./vi/wiki-pages.json";
import { LOCALES, serverTranslator, type Dictionary, type Language } from "./core";

const ui = { ...common, ...chat, ...admin, ...wiki, ...wikiPages, ...skills, ...knowledge, ...settings };

/** Every English text of the interface. A text without a translation fails the build. */
export type Message = keyof typeof ui;
export type LabelGroup = keyof typeof labels;

export const viTexts: Dictionary = ui;

/** Marks a text in a table outside a component; translate it with `t` when rendering. */
export const msg = (key: Message): Message => key;

const translateServer = serverTranslator(server);

/** The server writes times as 2026-12-31T16:17Z; people see them in their own time zone. */
function localTimes(language: Language, message: string): string {
  return message.replace(/\b\d{4}-\d\d-\d\dT\d\d:\d\dZ/g, (time) =>
    new Intl.DateTimeFormat(LOCALES[language], { dateStyle: "medium", timeStyle: "short" }).format(new Date(time)));
}

export const serverText = (language: Language, message: string): string =>
  localTimes(language, language === "vi" ? translateServer(message) : message);

const eventTranslators = new Map<string, (message: string) => string>();

/**
 * Translates a notification text or audit reason by the kind of event it belongs to.
 * Fields without templates hold text written by people and stay unchanged.
 */
export function eventText(
  language: Language, kind: "notification" | "audit", name: string, field: string, text: string,
): string {
  if (language !== "vi") return text;
  const path = `${kind}/${name}/${field}`;
  let translator = eventTranslators.get(path);
  if (!translator) {
    const templates = (events as Record<string, Record<string, Record<string, Dictionary>>>)[kind]?.[name]?.[field];
    translator = serverTranslator(templates ?? {});
    eventTranslators.set(path, translator);
  }
  return translator(text);
}

/** The name of a fixed value such as a role or a status; unknown values stay as they are. */
export function labelText(language: Language, group: LabelGroup, value: string | null | undefined): string {
  if (!value) return "";
  const entries: Record<string, Record<Language, string>> = labels[group];
  return Object.hasOwn(entries, value) ? entries[value][language] : value;
}
