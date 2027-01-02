"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";

type SearchEngine = {
  engine: "pages" | "passages";
  complete: boolean;
  texts: number;
  texts_missing: number;
  passages: number;
  vectors_missing: number;
};

const REFRESH_MS = 15_000;

export function SearchEngineCard({ revision }: { revision: number }) {
  const { t, formatNumber } = useI18n();
  const [state, setState] = useState<SearchEngine | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const waiting = !state || (!state.complete && state.engine === "pages");

  useEffect(() => {
    let stale = false;
    async function load() {
      try {
        const answer = await api<SearchEngine>("/api/settings/search");
        if (!stale) setState(answer);
      } catch (e) {
        if (!stale) setError(e instanceof Error ? e.message : t("Action failed"));
      }
    }
    void load();
    const timer = waiting ? setInterval(load, REFRESH_MS) : undefined;
    return () => {
      stale = true;
      clearInterval(timer);
    };
  }, [revision, waiting, t]);

  async function change(engine: SearchEngine["engine"]) {
    setBusy(true);
    setError("");
    try {
      setState(await api<SearchEngine>("/api/settings/search", { method: "PUT", body: { engine } }));
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Save failed"));
    } finally {
      setBusy(false);
    }
  }

  const active = state?.engine === "passages";
  return (
    <section className="rounded-xl border border-border bg-card p-6 shadow-sahara">
      <div className="flex items-center gap-3">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary/10">
          <span aria-hidden className="material-symbols-outlined text-base text-primary">manage_search</span>
        </div>
        <div>
          <h3 className="text-base font-semibold text-foreground">{t("Search in passages")}</h3>
          <p className="text-xs text-muted-foreground">
            {t("Finds every part of long pages and the original text of documents, by meaning and by exact words.")}
          </p>
        </div>
      </div>
      {state && (
        <div className="mt-4 flex flex-col items-start gap-3 text-sm">
          <p>
            {t("Prepared: {texts} of {allTexts} texts, {vectors} of {allVectors} passages", {
              texts: formatNumber(state.texts - state.texts_missing),
              allTexts: formatNumber(state.texts),
              vectors: formatNumber(state.passages - state.vectors_missing),
              allVectors: formatNumber(state.passages),
            })}
          </p>
          {!active && (
            <p className="text-xs text-muted-foreground">
              {state.complete
                ? t("The data is complete. You can switch now.")
                : t("The data is being prepared in the background. The former search works until you switch.")}
            </p>
          )}
          <Button
            variant={active ? "outline" : "default"}
            size="lg"
            disabled={busy || (!active && !state.complete)}
            onClick={() => change(active ? "pages" : "passages")}
          >
            {active ? t("Go back to the former search") : t("Use this search")}
          </Button>
        </div>
      )}
      {error && <p role="alert" className="mt-3 text-sm text-destructive">{error}</p>}
    </section>
  );
}
