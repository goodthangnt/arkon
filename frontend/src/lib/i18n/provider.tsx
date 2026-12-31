"use client";

import { createContext, Fragment, useContext, useMemo, type ReactNode } from "react";
import { findText, LOCALES, translate, type Language, type Values } from "./core";
import { eventText, labelText, serverText, viTexts, type LabelGroup, type Message } from "./dictionary";

type DateInput = string | number | Date;

function createI18n(language: Language) {
  const locale = LOCALES[language];
  const format = (value: DateInput, options: Intl.DateTimeFormatOptions) => {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "" : new Intl.DateTimeFormat(locale, options).format(date);
  };
  const formatDate = (value: DateInput, options?: Intl.DateTimeFormatOptions) =>
    format(value, options ?? { dateStyle: "medium" });

  return {
    language,
    t: (key: Message, values?: Values) => translate(language, viTexts, key, values),
    /** Like `t`, with elements as values: rich("Delete {name}?", { name: <b>…</b> }) */
    rich: (key: Message, values: Record<string, ReactNode>): ReactNode =>
      findText(language, viTexts, key).split(/(\{\w+\})/g).map((part, i) => {
        const name = /^\{(\w+)\}$/.exec(part)?.[1];
        return <Fragment key={i}>{name && Object.hasOwn(values, name) ? values[name] : part}</Fragment>;
      }),
    serverText: (message: string | null | undefined) => (message ? serverText(language, message) : ""),
    eventText: (kind: "notification" | "audit", name: string, field: string, text: string | null | undefined) =>
      text ? eventText(language, kind, name, field, text) : "",
    label: (group: LabelGroup, value: string | null | undefined) => labelText(language, group, value),
    formatDate,
    formatDateTime: (value: DateInput) => format(value, { dateStyle: "medium", timeStyle: "short" }),
    formatTime: (value: DateInput) => format(value, { timeStyle: "short" }),
    formatNumber: (value: number, options?: Intl.NumberFormatOptions) =>
      new Intl.NumberFormat(locale, options).format(value),
    /** "5 minutes ago"; a date after a week. */
    relativeTime: (value: DateInput) => {
      const seconds = (new Date(value).getTime() - Date.now()) / 1000;
      if (Number.isNaN(seconds)) return "";
      const relative = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
      const size = Math.abs(seconds);
      if (size < 60) return relative.format(0, "second");
      if (size < 3600) return relative.format(Math.trunc(seconds / 60), "minute");
      if (size < 86_400) return relative.format(Math.trunc(seconds / 3600), "hour");
      if (size < 7 * 86_400) return relative.format(Math.trunc(seconds / 86_400), "day");
      return formatDate(value);
    },
  };
}

export type I18n = ReturnType<typeof createI18n>;

const I18nContext = createContext<I18n | null>(null);

export function I18nProvider({ language, children }: { language: Language; children: ReactNode }) {
  const value = useMemo(() => createI18n(language), [language]);
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18n {
  const context = useContext(I18nContext);
  if (!context) throw new Error("useI18n must be used within I18nProvider"); // i18n-ignore: for developers
  return context;
}
