import { parseLanguage, translate, type Language, type Values } from "./core";
import { serverText, viTexts, type Message } from "./dictionary";

/** The language of the page, for code outside React that runs in the browser only. */
export const currentLanguage = (): Language =>
  parseLanguage(typeof document === "undefined" ? undefined : document.documentElement.lang);

export const currentText = (key: Message, values?: Values): string =>
  translate(currentLanguage(), viTexts, key, values);

export const currentServerText = (message: string): string => serverText(currentLanguage(), message);
