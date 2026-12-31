import { cookies } from "next/headers";
import { LANGUAGE_COOKIE, parseLanguage, translate, type Values } from "./core";
import { viTexts, type Message } from "./dictionary";

/** Language and translation for server components, from the visitor's cookie. */
export async function getI18n() {
  const language = parseLanguage((await cookies()).get(LANGUAGE_COOKIE)?.value);
  return {
    language,
    t: (key: Message, values?: Values) => translate(language, viTexts, key, values),
  };
}
