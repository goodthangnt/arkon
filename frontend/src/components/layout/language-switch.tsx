"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { cn } from "@/lib/utils";
import type { Language } from "@/lib/i18n/core";
import { useI18n } from "@/lib/i18n/provider";

/** Each language is named in its own language, so everybody finds theirs. */
export const LANGUAGES: { code: Language; name: string }[] = [
  { code: "vi", name: "Tiếng Việt" }, // i18n-ignore: name of the language
  { code: "en", name: "English" }, // i18n-ignore: name of the language
];

export function useLanguageChange() {
  const router = useRouter();
  const [failed, setFailed] = useState(false);

  const change = async (language: Language) => {
    setFailed(false);
    try {
      const res = await fetch("/language", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language }),
      });
      if (!res.ok) throw new Error(String(res.status));
      router.refresh();
    } catch {
      setFailed(true);
    }
  };

  return { change, failed };
}

export function LanguageSwitch({ className }: { className?: string }) {
  const { language, t } = useI18n();
  const { change, failed } = useLanguageChange();

  return (
    <div className={cn("flex flex-wrap items-center gap-1 text-xs", className)} role="group" aria-label={t("Language")}>
      {LANGUAGES.map(({ code, name }) => (
        <button
          key={code}
          type="button"
          lang={code}
          aria-pressed={language === code}
          onClick={() => change(code)}
          className={cn(
            "rounded-md px-2 py-1 transition-colors cursor-pointer",
            language === code
              ? "bg-secondary font-semibold text-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {name}
        </button>
      ))}
      {failed && (
        <span role="alert" className="text-destructive">{t("The language could not be changed.")}</span>
      )}
    </div>
  );
}
