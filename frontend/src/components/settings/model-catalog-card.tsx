"use client";

import { useEffect, useState } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { TEST_TIMEOUT_MS } from "./omniroute-card";

// Shape shared by LLMSpecOut and VisionSpecOut on the backend. Cards pick which
// fields to display via the `renderMeta` prop so this component stays generic.
export type ModelSpec = {
  id: string;
  provider: string;
  model_id: string;
  label: string;
  notes: string | null;
  api_key_configured: boolean; // a switch to this model needs no new key
  via_router: boolean;
  // LLM-specific
  context_window_tokens?: number;
  max_output_tokens?: number;
  supports_tools?: boolean;
  supports_vision?: boolean;
  cost_per_1m_input_tokens?: number | null;
  cost_per_1m_output_tokens?: number | null;
  // Vision-specific
  max_image_size_mb?: number;
  cost_per_image?: number | null;
};

type CatalogResp = {
  active_spec_id: string | null;
  active_via_router: boolean;
  specs: ModelSpec[];
};

export function ModelCatalogCard({
  title,
  description,
  icon,
  catalogUrl,
  switchUrl,
  revision,
  onChanged,
  renderMeta,
}: {
  title: string;
  description: string;
  icon: string;
  catalogUrl: string;
  switchUrl: string;
  revision: number; // reloads the card when it changes
  onChanged: () => void;
  renderMeta?: (spec: ModelSpec) => React.ReactNode;
}) {
  const { t, serverText } = useI18n();
  const [catalog, setCatalog] = useState<CatalogResp | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [apiKey, setApiKey] = useState<string>("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  async function refresh() {
    try {
      const c = await api<CatalogResp>(catalogUrl);
      setCatalog(c);
      setSelected(c.active_via_router ? null : c.active_spec_id);
      setApiKey(""); // a typed key belongs to the model that was selected
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to load the models"));
    }
  }

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [revision]);

  // Models that run through OmniRoute are chosen in its own card
  const specs = catalog?.specs.filter((s) => !s.via_router) ?? [];
  const activeId = catalog && !catalog.active_via_router ? catalog.active_spec_id : null;
  const selectedSpec = specs.find((s) => s.id === selected) ?? null;
  const isActiveSelected = selectedSpec?.id === activeId;
  const willSwitch = !!selectedSpec && !isActiveSelected;
  const hasNewKey = apiKey.trim().length > 0;
  const canSave =
    !!selectedSpec && (hasNewKey || (willSwitch && selectedSpec.api_key_configured));

  async function handleSave() {
    if (!selectedSpec) return;
    setSaving(true);
    setError("");
    setSaved(false);
    try {
      // The server tests the model, then saves model and key together
      await api(switchUrl, {
        method: "POST",
        timeoutMs: TEST_TIMEOUT_MS,
        body: { model_spec_id: selectedSpec.id, ...(hasNewKey ? { api_key: apiKey.trim() } : {}) },
      });
      onChanged();
      setSaved(true);
      setTimeout(() => setSaved(false), 2500);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Save failed"));
    } finally {
      setSaving(false);
    }
  }

  if (!catalog) {
    return (
      <div className="bg-card rounded-xl p-6 border border-border shadow-sahara">
        <h3 className="text-base font-semibold text-foreground">{title}</h3>
        {error ? (
          <p className="text-sm text-destructive">{error}</p>
        ) : (
          <p className="text-sm text-muted-foreground">{t("Loading…")}</p>
        )}
      </div>
    );
  }

  return (
    <div className="bg-card rounded-xl p-6 border border-border shadow-sahara">
      <div className="flex items-center gap-3 mb-4">
        <div className="w-9 h-9 rounded-lg bg-primary/10 flex items-center justify-center">
          <span className="material-symbols-outlined text-primary text-base">{icon}</span>
        </div>
        <div className="flex-1">
          <h3 className="text-base font-semibold text-foreground">{title}</h3>
          <p className="text-xs text-muted-foreground">{description}</p>
        </div>
      </div>

      {catalog.active_via_router && (
        <p className="mb-3 text-xs text-muted-foreground">
          {t("OmniRoute is in use now. Choosing a model here replaces it for this use.")}
        </p>
      )}
      {activeId && !specs.some((s) => s.id === activeId) && (
        <p className="mb-3 text-xs text-muted-foreground">
          {t("The model in use is not in this list: {model}", { model: activeId })}
        </p>
      )}

      {/* Model list */}
      <div className="flex flex-col gap-2 mb-4">
        {specs.map((spec) => {
          const isActive = spec.id === activeId;
          const isChecked = spec.id === selected;
          return (
            <label
              key={spec.id}
              className={`flex items-start gap-3 p-3 rounded-lg border cursor-pointer transition-colors ${
                isChecked ? "border-primary bg-primary/5" : "border-border hover:bg-accent/30"
              }`}
            >
              <input
                type="radio"
                name={`${title}-spec`}
                value={spec.id}
                checked={isChecked}
                onChange={() => {
                  setSelected(spec.id);
                  setApiKey(""); // it belongs to the provider chosen before
                }}
                disabled={saving}
                className="mt-1"
              />
              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-sm font-medium">{spec.label}</span>
                  <span className="text-[10px] uppercase tracking-wide text-muted-foreground bg-secondary/40 px-1.5 py-0.5 rounded">
                    {spec.provider}
                  </span>
                  {isActive && (
                    <span className="text-[10px] uppercase tracking-wide bg-green-500/15 text-green-700 dark:text-green-400 px-1.5 py-0.5 rounded">
                      {t("Active||model in use")}
                    </span>
                  )}
                </div>
                {renderMeta && (
                  <div className="text-[11px] text-muted-foreground mt-1">
                    {renderMeta(spec)}
                  </div>
                )}
                {spec.notes && (
                  <p className="text-[11px] text-muted-foreground/80 mt-1 italic">{serverText(spec.notes)}</p>
                )}
              </div>
            </label>
          );
        })}
      </div>

      {/* API key — single per capability */}
      {selectedSpec && (
        <div className="mb-4 flex flex-col gap-1.5">
          <Label htmlFor={`${title}-key`} className="text-xs">
            {t("API key")}
            {selectedSpec.api_key_configured && (
              <span className="ml-2 text-green-600 dark:text-green-400">✓ {t("saved")}</span>
            )}
          </Label>
          <Input
            id={`${title}-key`}
            type="password"
            autoComplete="new-password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder={
              selectedSpec.api_key_configured ? t("Replace existing key…") : t("Paste API key")
            }
            className="bg-background"
          />
        </div>
      )}

      <div className="flex items-center gap-3">
        <button
          disabled={!canSave || saving}
          onClick={handleSave}
          className="bg-primary text-primary-foreground px-4 py-2 rounded-lg text-sm font-medium hover:bg-primary/90 disabled:opacity-50"
        >
          {saving ? t("Testing and saving…") : willSwitch ? t("Switch & Save") : t("Save")}
        </button>
        {saved && (
          <span className="text-xs text-green-600 dark:text-green-400 flex items-center gap-1">
            <span className="material-symbols-outlined text-sm">check_circle</span>
            {t("Saved")}
          </span>
        )}
        {error && <p className="text-xs text-destructive">{error}</p>}
      </div>
    </div>
  );
}
