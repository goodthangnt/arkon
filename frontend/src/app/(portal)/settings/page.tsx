"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useI18n, type I18n } from "@/lib/i18n/provider";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/shared/page-header";
import { EmbeddingSettingsCard } from "@/components/settings/embedding-settings-card";
import { OmniRouteCard, type OmniRoute } from "@/components/settings/omniroute-card";
import { NotificationChannelsCard } from "@/components/settings/notification-channels-card";
import {
  ModelCatalogCard,
  type ModelSpec,
} from "@/components/settings/model-catalog-card";

type Format = Pick<I18n, "t" | "formatNumber">;

function tokens({ formatNumber }: Format, n: number | undefined): string {
  return n ? formatNumber(n) : "—";
}

function dollars({ formatNumber }: Format, n: number | null | undefined): string {
  return n == null ? "—" : formatNumber(n, { style: "currency", currency: "USD" });
}

function llmMeta(s: ModelSpec, i18n: Format) {
  const { t } = i18n;
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-0.5">
      <span>{t("Context: {n} tokens", { n: tokens(i18n, s.context_window_tokens) })}</span>
      <span>{t("Out: {n}", { n: tokens(i18n, s.max_output_tokens) })}</span>
      {s.supports_tools && <span className="text-green-600 dark:text-green-400">{t("tools")}</span>}
      {s.supports_vision && <span className="text-blue-600 dark:text-blue-400">{t("vision")}</span>}
      <span>
        {t("{input} in / {output} out per 1M", {
          input: dollars(i18n, s.cost_per_1m_input_tokens),
          output: dollars(i18n, s.cost_per_1m_output_tokens),
        })}
      </span>
    </div>
  );
}

function visionMeta(s: ModelSpec, i18n: Format) {
  const { t } = i18n;
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-0.5">
      <span>{t("Max image: {n} MB", { n: s.max_image_size_mb ?? "—" })}</span>
      <span>{t("{price} per 1M input tokens", { price: dollars(i18n, s.cost_per_1m_input_tokens) })}</span>
      {s.cost_per_image != null && (
        <span>{t("{price} / image", { price: dollars(i18n, s.cost_per_image) })}</span>
      )}
    </div>
  );
}

export default function SettingsPage() {
  const { user } = useAuth();
  const router = useRouter();
  const i18n = useI18n();
  const { t } = i18n;
  const [omniroute, setOmniroute] = useState<OmniRoute | null>(null);
  const [error, setError] = useState("");
  // Every change in one card can change what the others show
  const [revision, setRevision] = useState(0);
  const [providersToggled, setProvidersToggled] = useState<boolean | null>(null);
  const isAdmin = user?.role === "admin";

  useEffect(() => {
    if (user && user.role !== "admin") {
      router.replace("/");
    }
  }, [user, router]);

  const load = useCallback(async () => {
    try {
      setOmniroute(await api<OmniRoute>("/api/settings/omniroute"));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Action failed"));
    }
  }, [t]);

  useEffect(() => {
    if (isAdmin) void load();
  }, [isAdmin, load]);

  async function reload() {
    await load();
    setRevision((n) => n + 1);
  }

  if (!isAdmin) {
    return (
      <div className="flex items-center justify-center py-16">
        <span className="material-symbols-outlined text-3xl text-muted-foreground animate-spin">
          progress_activity
        </span>
      </div>
    );
  }

  // Also on a new system, where nothing runs through OmniRoute yet
  const usesProvider =
    !!omniroute &&
    (!omniroute.base_url || [omniroute.llm, omniroute.vision].some((model) => model && !model.via_router));
  const providersOpen = providersToggled ?? usesProvider;

  return (
    <>
      <PageHeader
        title={t("Settings")}
        description={t("Choose the AI models that write the wiki, read images and search, and how notifications are sent.")}
      />

      <div className="flex flex-col gap-6">
        {omniroute && <OmniRouteCard current={omniroute} onChanged={reload} />}
        {(!omniroute || error) && (
          <div className="rounded-xl border border-border bg-card p-6 shadow-sahara">
            <h3 className="text-base font-semibold text-foreground">OmniRoute</h3>
            {error ? (
              <div className="flex flex-wrap items-center gap-3">
                <p className="text-sm text-destructive">{error}</p>
                <Button variant="outline" size="sm" onClick={reload}>{t("Try again")}</Button>
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">{t("Loading…")}</p>
            )}
          </div>
        )}

        <EmbeddingSettingsCard
          routerAddress={omniroute?.key_configured ? omniroute.base_url : null}
          revision={revision}
          onChanged={reload}
        />

        <section className="flex flex-col gap-6">
          <button
            type="button"
            aria-expanded={providersOpen}
            onClick={() => setProvidersToggled(!providersOpen)}
            className="flex items-center gap-2 text-left"
          >
            <span aria-hidden className="material-symbols-outlined text-muted-foreground">
              {providersOpen ? "expand_more" : "chevron_right"}
            </span>
            <span>
              <span className="block text-sm font-semibold text-foreground">{t("Direct provider access")}</span>
              <span className="block text-xs text-muted-foreground">
                {t("Use a model with the API key of its provider, without OmniRoute.")}
              </span>
            </span>
          </button>

          {providersOpen && (
            <>
              <ModelCatalogCard
                title={t("LLM Model")}
                description={t("Used for entity extraction, planning, and wiki compilation.")}
                icon="psychology"
                catalogUrl="/api/settings/llm/catalog"
                switchUrl="/api/settings/llm/switch"
                revision={revision}
                onChanged={reload}
                renderMeta={(spec) => llmMeta(spec, i18n)}
              />
              <ModelCatalogCard
                title={t("Vision Model")}
                description={t("Used for image analysis during document ingestion.")}
                icon="visibility"
                catalogUrl="/api/settings/vision/catalog"
                switchUrl="/api/settings/vision/switch"
                revision={revision}
                onChanged={reload}
                renderMeta={(spec) => visionMeta(spec, i18n)}
              />
            </>
          )}
        </section>

        <NotificationChannelsCard />
      </div>
    </>
  );
}
