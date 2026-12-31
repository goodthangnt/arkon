"use client";

import { useEffect } from "react";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n/provider";

export default function PageError({ error, reset }: { error: unknown; reset: () => void }) {
  const { t } = useI18n();
  useEffect(() => console.error(error), [error]);

  return (
    <div role="alert" className="min-h-[50vh] flex flex-col items-center justify-center gap-4 px-6 text-center">
      <h1 className="text-2xl text-foreground">{t("Something went wrong")}</h1>
      <p className="text-sm text-muted-foreground">{t("The page could not be shown. Try again, or reload the page.")}</p>
      <Button onClick={reset}>{t("Try again")}</Button>
    </div>
  );
}
