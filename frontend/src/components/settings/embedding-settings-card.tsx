"use client";

import { useEffect, useState } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { TEST_TIMEOUT_MS } from "./omniroute-card";

type EmbeddingSpec = {
  id: string;
  provider: string;
  model_id: string;
  dimension: number;
  label: string;
  cost_per_1m_tokens: number | null;
  notes: string | null;
  api_key_configured: boolean; // a switch to this model needs no new key
  via_router: boolean;
};

type CatalogResp = {
  active_spec_id: string | null;
  specs: EmbeddingSpec[];
};

type StatusResp = {
  active_spec_id: string | null;
  total_pages: number;
  embedded_pages: number;
  current_job: JobResp | null;
};

type JobResp = {
  id: string;
  model_spec_id: string;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  total_pages: number;
  done_pages: number;
  error_message: string | null;
};

export function EmbeddingSettingsCard({
  routerAddress,
  revision,
  onChanged,
}: {
  routerAddress: string | null; // of the saved OmniRoute connection
  revision: number; // reloads the card when it changes
  onChanged: () => void;
}) {
  const { t, rich, serverText } = useI18n();
  const [catalog, setCatalog] = useState<CatalogResp | null>(null);
  const [status, setStatus] = useState<StatusResp | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [address, setAddress] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [revision]);

  // Poll active job every 2s while one is running.
  useEffect(() => {
    const job = status?.current_job;
    if (!job || (job.status !== "pending" && job.status !== "running")) return;
    const timer = setInterval(() => {
      void refreshStatus();
    }, 2000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.current_job?.id, status?.current_job?.status]);

  async function refresh() {
    try {
      const [c, s] = await Promise.all([
        api<CatalogResp>("/api/settings/embeddings/catalog"),
        api<StatusResp>("/api/settings/embeddings/status"),
      ]);
      setCatalog(c);
      setStatus(s);
      setSelected((prev) => prev ?? c.active_spec_id);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to load the models"));
    }
  }

  async function refreshStatus() {
    try {
      const s = await api<StatusResp>("/api/settings/embeddings/status");
      const running = s.current_job?.status === "pending" || s.current_job?.status === "running";
      if (running) setStatus(s);
      else onChanged(); // the model in use may be another one now
    } catch {
      // ignore — keep last known
    }
  }

  const selectedSpec = catalog?.specs.find((s) => s.id === selected) ?? null;
  const job = status?.current_job ?? null;
  const jobBusy = job && (job.status === "pending" || job.status === "running");
  const isActiveSelected = selectedSpec?.id === catalog?.active_spec_id;
  const willSwitch = !!selectedSpec && !isActiveSelected;
  // A model that runs through OmniRoute uses the connection saved in its card. Only if
  // there is none yet, the address and key are entered here.
  const viaRouter = !!selectedSpec?.via_router;
  const needsAddress = viaRouter && !isActiveSelected && !routerAddress;
  const showsKey = !!selectedSpec && (!viaRouter || needsAddress);
  const hasNewKey = showsKey && apiKey.trim().length > 0;
  const canSave =
    !!selectedSpec &&
    !jobBusy &&
    (!needsAddress || address.trim().length > 0) &&
    (hasNewKey || (willSwitch && selectedSpec.api_key_configured));

  async function handleSave() {
    if (!selectedSpec) return;
    setSaving(true);
    setError("");
    try {
      // The server tests the model first. A new key alone needs no rebuild.
      await api("/api/settings/embeddings/switch", {
        method: "POST",
        timeoutMs: TEST_TIMEOUT_MS,
        body: {
          model_spec_id: selectedSpec.id,
          reembed: willSwitch,
          ...(hasNewKey ? { api_key: apiKey.trim() } : {}),
          ...(needsAddress ? { base_url: address.trim() } : {}),
        },
      });
      setApiKey("");
      setAddress("");
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Save failed"));
    } finally {
      setSaving(false);
    }
  }

  async function cancelJob() {
    if (!job) return;
    try {
      await api(`/api/settings/embeddings/jobs/${job.id}/cancel`, {
        method: "POST",
      });
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Cancel failed"));
    }
  }

  if (!catalog || !status) {
    return (
      <div className="bg-card rounded-xl p-6 border border-border shadow-sahara">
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
          <span className="material-symbols-outlined text-primary text-base">data_array</span>
        </div>
        <div className="flex-1">
          <h3 className="text-base font-semibold text-foreground">{t("Search model")}</h3>
          <p className="text-xs text-muted-foreground">
            {t("Finds the right passages for a question. Changing the model rebuilds the search data of the whole wiki.")}
          </p>
        </div>
      </div>

      {/* Job progress */}
      {jobBusy && (
        <div className="mb-4 p-3 rounded-lg bg-blue-50 dark:bg-blue-950/30 border border-blue-200 dark:border-blue-800">
          <div className="flex items-center justify-between text-xs mb-1.5">
            <span>
              {rich("Rebuilding the search data for {model}: {done} of {total} parts", {
                model: <strong>{job.model_spec_id}</strong>,
                done: job.done_pages,
                total: job.total_pages,
              })}
            </span>
            <button onClick={cancelJob} className="text-xs underline hover:no-underline">
              {t("Cancel")}
            </button>
          </div>
          <div className="h-2 rounded bg-blue-100 dark:bg-blue-900 overflow-hidden">
            <div
              className="h-full bg-blue-500 transition-all"
              style={{
                width: `${
                  job.total_pages > 0 ? Math.round((job.done_pages / job.total_pages) * 100) : 0
                }%`,
              }}
            />
          </div>
        </div>
      )}

      {job?.status === "failed" && (
        <div className="mb-4 p-3 rounded-lg bg-red-50 dark:bg-red-950/30 border border-red-200 dark:border-red-800 text-xs">
          <strong>{t("The search data could not be rebuilt:")}</strong>{" "}
          {serverText(job.error_message) || t("Unknown")}
        </div>
      )}

      {/* Model list — name + provider only */}
      <div className="flex flex-col gap-2 mb-4">
        {catalog.specs.map((spec) => {
          const isActive = spec.id === catalog.active_spec_id;
          const isChecked = spec.id === selected;
          return (
            <label
              key={spec.id}
              className={`flex items-center gap-3 p-3 rounded-lg border cursor-pointer transition-colors ${
                isChecked ? "border-primary bg-primary/5" : "border-border hover:bg-accent/30"
              }`}
            >
              <input
                type="radio"
                name="embedding-spec"
                value={spec.id}
                checked={isChecked}
                onChange={() => {
                  setSelected(spec.id);
                  setApiKey(""); // it belongs to the provider chosen before
                }}
                disabled={!!jobBusy || saving}
              />
              <span className="text-sm font-medium flex-1">{spec.model_id}</span>
              <span className="text-xs text-muted-foreground">
                {spec.via_router ? "OmniRoute" : spec.provider}
              </span>
              {isActive && (
                <span className="text-[10px] uppercase tracking-wide bg-green-500/15 text-green-700 dark:text-green-400 px-1.5 py-0.5 rounded">
                  {t("Active||model in use")}
                </span>
              )}
            </label>
          );
        })}
      </div>

      {viaRouter && !needsAddress && (
        <p className="mb-4 text-xs text-muted-foreground">
          {isActiveSelected
            ? t("Change the address and API key of this model in the OmniRoute card.")
            : t("This model uses the saved OmniRoute connection: {address}", { address: routerAddress ?? "" })}
        </p>
      )}
      {needsAddress && (
        <div className="mb-4 flex flex-col gap-1.5">
          <Label htmlFor="embedding-address" className="text-xs">{t("Address of OmniRoute")}</Label>
          <Input
            id="embedding-address"
            type="url"
            value={address}
            onChange={(e) => setAddress(e.target.value)}
            // i18n-ignore: example
            placeholder="http://router.example/v1"
            className="bg-background"
          />
        </div>
      )}

      {/* API key */}
      {showsKey && (
        <div className="mb-4 flex flex-col gap-1.5">
          <Label htmlFor="embedding-key" className="text-xs">
            {t("API key for {provider}", { provider: viaRouter ? "OmniRoute" : selectedSpec.provider })}
            {selectedSpec.api_key_configured && (
              <span className="ml-2 text-green-600 dark:text-green-400">✓ {t("saved")}</span>
            )}
          </Label>
          <Input
            id="embedding-key"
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

      {/* Single Save button */}
      <div className="flex items-center gap-3">
        <button
          disabled={!canSave || saving}
          onClick={handleSave}
          className="bg-primary text-primary-foreground px-4 py-2 rounded-lg text-sm font-medium hover:bg-primary/90 disabled:opacity-50"
        >
          {saving ? t("Testing and saving…") : t("Save")}
        </button>
        {error && <p className="text-xs text-destructive">{error}</p>}
      </div>
    </div>
  );
}
