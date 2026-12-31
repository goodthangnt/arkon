"use client";

import { useEffect } from "react";
import { currentLanguage, currentText } from "@/lib/i18n/current";

/** Replaces the whole document, so neither the provider nor the global styles exist here. */
export default function GlobalError({ error, reset }: { error: unknown; reset: () => void }) {
  useEffect(() => console.error(error), [error]);

  return (
    <html lang={currentLanguage()}>
      <body style={{ fontFamily: "system-ui, sans-serif", textAlign: "center", paddingTop: "20vh" }}>
        <title>{currentText("Something went wrong")}</title>
        <h1>{currentText("Something went wrong")}</h1>
        <p>{currentText("The page could not be shown. Try again, or reload the page.")}</p>
        <button type="button" onClick={reset}>{currentText("Try again")}</button>
      </body>
    </html>
  );
}
