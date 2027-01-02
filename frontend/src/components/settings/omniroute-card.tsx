"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api } from "@/lib/api";
import { msg, type Message } from "@/lib/i18n/dictionary";
import { useI18n } from "@/lib/i18n/provider";
import { RouterModelPicker, type RouterModel } from "./router-model-picker";

/** Saving tests up to three models, which takes longer than a usual request. */
export const TEST_TIMEOUT_MS = 120_000;

type ActiveModel = { model_id: string; label: string; via_router: boolean; context_window_tokens: number | null };

export type OmniRoute = {
  base_url: string | null;
  key_configured: boolean;
  same_connection: boolean;
  llm: ActiveModel | null;
  vision: ActiveModel | null;
  embedding: { model_id: string; dimension: number; via_router: boolean } | null;
};

type Capability = "llm" | "vision" | "embedding";
type Check = { status: "ok" | "quota" | "failed"; message: string };
type Outcome = {
  saved: boolean;
  needs_confirmation: boolean;
  results: Partial<Record<Capability, Check>>;
  warnings: string[];
};

const USES: { capability: Capability; name: Message }[] = [
  { capability: "llm", name: msg("Writing the wiki") },
  { capability: "vision", name: msg("Reading images") },
  { capability: "embedding", name: msg("Search||use of a model") },
];

const CHECK_STYLES = {
  ok: { icon: "check_circle", className: "text-green-600 dark:text-green-400" },
  quota: { icon: "hourglass_top", className: "text-amber-700 dark:text-amber-400" },
  failed: { icon: "error", className: "text-destructive" },
};

/** The models of one connection, or why they could not be read. */
type ModelList = { connection: string; models: RouterModel[] | null; error: string };

export function OmniRouteCard({ current, onChanged }: { current: OmniRoute; onChanged: () => Promise<void> }) {
  const { t, serverText, formatNumber } = useI18n();
  // null: as saved
  const [addressDraft, setAddressDraft] = useState<string | null>(null);
  const [llmDraft, setLlmDraft] = useState<string | null>(null);
  const [visionDraft, setVisionDraft] = useState<string | null>(null);
  const [apiKey, setApiKey] = useState("");
  const [list, setList] = useState<ModelList | null>(null);
  const [busy, setBusy] = useState<"list" | "test" | "save" | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [tested, setTested] = useState(false);
  const [error, setError] = useState("");

  const savedAddress = current.base_url ?? "";
  const address = (addressDraft ?? savedAddress).trim();
  const key = apiKey.trim();
  const addressChanged = address !== savedAddress;
  const connectionChanged = addressChanged || key !== "";
  const connection = JSON.stringify([address, key]);
  const keyRequired = addressChanged || !current.key_configured;
  const canList = address !== "" && (key !== "" || !keyRequired);

  const loadsItself = canList && !connectionChanged;
  const listed = list?.connection === connection ? list : null;
  const listing = busy === "list" || (loadsItself && !listed);
  const models = listed?.models ?? null;

  async function readModels(): Promise<ModelList> {
    try {
      const answer = await api<{ models: RouterModel[] }>("/api/settings/omniroute/models", {
        method: "POST",
        body: { base_url: address, ...(key ? { api_key: key } : {}) },
      });
      return { connection, models: answer.models, error: "" };
    } catch (e) {
      return { connection, models: null, error: e instanceof Error ? e.message : t("Failed to load the models") };
    }
  }

  // The saved connection loads its list itself; a new one waits for the button, so that
  // no half-typed address is contacted.
  const loadNow = loadsItself && !listed;
  useEffect(() => {
    if (!loadNow) return;
    let stale = false;
    void readModels().then((result) => {
      if (!stale) setList(result);
    });
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadNow, connection]);

  async function loadModels() {
    setBusy("list");
    setList(await readModels());
    setBusy(null);
  }

  function edited() {
    setOutcome(null);
    setError("");
  }

  async function submit(save: boolean, acceptQuota = false) {
    setBusy(save ? "save" : "test");
    edited();
    try {
      const result = await api<Outcome>(save ? "/api/settings/omniroute" : "/api/settings/omniroute/test", {
        method: save ? "PUT" : "POST",
        timeoutMs: TEST_TIMEOUT_MS,
        body: {
          base_url: address,
          ...(key ? { api_key: key } : {}),
          ...(llmDraft ? { llm_model: llmDraft } : {}),
          ...(visionDraft ? { vision_model: visionDraft } : {}),
          accept_quota: acceptQuota,
        },
      });
      setOutcome(result);
      setTested(!save);
      if (result.saved) {
        await onChanged(); // first, so that the old address does not appear again
        setAddressDraft(null);
        setLlmDraft(null);
        setVisionDraft(null);
        setApiKey("");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Save failed"));
    } finally {
      setBusy(null);
    }
  }

  const llm = llmDraft ?? (current.llm?.via_router ? current.llm.model_id : null);
  const vision = visionDraft ?? (current.vision?.via_router ? current.vision.model_id : null);
  const throughRouter = USES.filter(({ capability }) => current[capability]?.via_router);
  const canSubmit = !busy && !!models && (!!llm || !!vision || !!current.embedding?.via_router);
  const refused = outcome && !outcome.saved && !outcome.needs_confirmation && !tested;

  function directHint(active: ActiveModel | null, draft: string | null, reset: () => void) {
    if (draft) {
      return (
        <button type="button" onClick={reset} disabled={!!busy} className="self-start text-xs underline hover:no-underline">
          {t("Keep the current setting")}
        </button>
      );
    }
    if (!active || active.via_router) return null;
    return (
      <p className="text-xs text-muted-foreground">
        {t("{model} is used directly at its provider now. Choose a model here to use OmniRoute instead.", {
          model: active.label,
        })}
      </p>
    );
  }

  return (
    <section className="rounded-xl border border-border bg-card p-6 shadow-sahara">
      <div className="mb-4 flex items-center gap-3">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary/10">
          <span className="material-symbols-outlined text-base text-primary">hub</span>
        </div>
        <div>
          <h3 className="text-base font-semibold text-foreground">OmniRoute</h3>
          <p className="text-xs text-muted-foreground">
            {t("One address and one API key for all AI models that run through OmniRoute.")}
          </p>
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="omniroute-address" className="text-xs">{t("Address")}</Label>
          <Input
            id="omniroute-address"
            type="url"
            value={addressDraft ?? savedAddress}
            onChange={(e) => {
              setAddressDraft(e.target.value);
              edited();
            }}
            // i18n-ignore: example
            placeholder="http://router.example/v1"
            disabled={!!busy}
            className="bg-background"
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="omniroute-key" className="text-xs">
            {t("API key")}
            {keyRequired && <span className="text-destructive"> *</span>}
          </Label>
          <Input
            id="omniroute-key"
            type="password"
            autoComplete="new-password"
            value={apiKey}
            onChange={(e) => {
              setApiKey(e.target.value);
              edited();
            }}
            placeholder={keyRequired ? t("Paste API key") : t("Saved. Enter a new key to replace it.")}
            required={keyRequired}
            aria-describedby={addressChanged && current.key_configured ? "omniroute-key-reason" : undefined}
            disabled={!!busy}
            className="bg-background"
          />
          {addressChanged && current.key_configured && (
            <p id="omniroute-key-reason" className="text-xs text-muted-foreground">
              {t("The address changed. Enter the key again, so that the saved key is not sent to another server.")}
            </p>
          )}
        </div>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-3">
        {(connectionChanged || !canList) && !models && (
          <Button variant="outline" onClick={loadModels} disabled={!canList || !!busy}>
            {t("Load models")}
          </Button>
        )}
        {listing && <p className="text-xs text-muted-foreground">{t("Loading the models…")}</p>}
        {!listing && listed?.error && (
          <>
            <p role="alert" className="text-xs text-destructive">{listed.error}</p>
            {!connectionChanged && (
              <Button variant="outline" size="sm" onClick={loadModels} disabled={!!busy}>
                {t("Try again")}
              </Button>
            )}
          </>
        )}
        {!listing && !listed && connectionChanged && (
          <p className="text-xs text-muted-foreground">
            {t("Load the models of the new connection before you choose, test or save.")}
          </p>
        )}
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-2">
          <RouterModelPicker
            title={t("Writing the wiki")}
            capability="llm"
            models={models}
            value={llm}
            onChange={(id) => {
              setLlmDraft(id);
              edited();
            }}
            disabled={!models || !!busy}
          />
          {directHint(current.llm, llmDraft, () => {
            setLlmDraft(null);
            edited();
          })}
        </div>
        <div className="flex min-w-0 flex-col gap-2">
          <RouterModelPicker
            title={t("Reading images")}
            capability="vision"
            models={models}
            value={vision}
            onChange={(id) => {
              setVisionDraft(id);
              edited();
            }}
            disabled={!models || !!busy}
          />
          {directHint(current.vision, visionDraft, () => {
            setVisionDraft(null);
            edited();
          })}
        </div>
      </div>

      {current.embedding?.via_router && (
        <p className="mt-4 text-sm">
          <span className="font-medium">{t("Search||use of a model")}: </span>
          {t("{model}, {n} dimensions. Change the model in the card below.", {
            model: current.embedding.model_id,
            n: formatNumber(current.embedding.dimension),
          })}
        </p>
      )}

      {!current.same_connection && (
        <p className="mt-4 text-xs text-amber-700 dark:text-amber-400">
          {t("These uses do not all have the same connection now: {uses}. Saving moves all of them to the connection above.", {
            uses: throughRouter.map(({ name }) => t(name)).join(", "),
          })}
        </p>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Button variant="outline" size="lg" onClick={() => submit(false)} disabled={!canSubmit}>
          {busy === "test" ? t("Testing…") : t("Test")}
        </Button>
        <Button size="lg" onClick={() => submit(true)} disabled={!canSubmit}>
          {busy === "save" ? t("Testing and saving…") : t("Save")}
        </Button>
        {(busy === "test" || busy === "save") && (
          <p className="text-xs text-muted-foreground">{t("This can take up to two minutes.")}</p>
        )}
      </div>

      <div aria-live="polite" className="flex flex-col gap-2 text-sm [&:not(:empty)]:mt-4">
        {error && <p className="text-destructive">{error}</p>}
        {outcome &&
          USES.map(({ capability, name }) => {
            const result = outcome.results[capability];
            if (!result) return null;
            const style = CHECK_STYLES[result.status];
            return (
              <p key={capability} className="flex items-start gap-2">
                <span aria-hidden className={`material-symbols-outlined text-base ${style.className}`}>{style.icon}</span>
                <span className="min-w-0 break-words">
                  <span className="font-medium">{t(name)}: </span>
                  {serverText(result.message)}
                </span>
              </p>
            );
          })}
        {refused && (
          <p className="font-medium">{t("Nothing was saved. The previous setting is still in use.")}</p>
        )}
        {outcome?.warnings.includes("rollback_model_missing") && (
          <p className="text-amber-700 dark:text-amber-400">
            {t("Going back to the previous version of Arkon may not work with this connection.")}
          </p>
        )}
        {outcome?.warnings.includes("chat_models_need_test") && (
          <p className="text-amber-700 dark:text-amber-400">
            {t("The address changed, so every chat model below must be tested again.")}
          </p>
        )}
        {outcome?.needs_confirmation && !tested && (
          <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
            <p>
              {t("The AI quota is used up, so this setting could not be tested completely. Nothing is saved yet. Save it anyway?")}
            </p>
            <div className="flex gap-2">
              <Button onClick={() => submit(true, true)} disabled={!canSubmit}>{t("Save without a complete test")}</Button>
              <Button variant="outline" onClick={() => setOutcome(null)} disabled={!!busy}>{t("Cancel")}</Button>
            </div>
          </div>
        )}
        {outcome?.saved && (
          <p className="text-green-700 dark:text-green-400">
            {t("Saved. The next processing step uses it. Documents in progress finish their current step with the old connection, so keep the old key valid until then.")}
          </p>
        )}
      </div>
    </section>
  );
}
