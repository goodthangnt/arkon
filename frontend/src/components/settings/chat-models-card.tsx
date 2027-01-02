"use client";

import { useCallback, useEffect, useId, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { RouterModelPicker, type RouterModel, type Usability } from "./router-model-picker";

/** The test sends a text of the full size, which a local model reads slowly. */
const SAVE_TIMEOUT_MS = 280_000;

type ChatModel = {
  model_id: string;
  name: string;
  in_house: boolean;
  images: boolean;
  tools: boolean;
  ready: boolean;
  default: boolean;
};

type Current = {
  base_url: string | null;
  models: ChatModel[];
  search: { model_id: string | null; in_house: boolean };
};

/** Of the last 30 days. Questions stay private. */
type Usage = { model_id: string; answers: number; good: number; bad: number; failed: number };

type OfferedModel = { id: string; context_length: number | null; fitness: Usability };
type Saved = { saved: boolean; result: { status: "ok" | "quota" | "failed"; message: string } | null };

/** Adds a model, or changes one of the list when `item` is given. */
function ModelForm({
  item, taken, offered, listError, onSaved, onClose,
}: {
  item?: ChatModel;
  taken: string[];
  offered: OfferedModel[] | null;
  listError: string;
  onSaved: () => Promise<void>;
  onClose: () => void;
}) {
  const { t, serverText } = useI18n();
  const id = useId();
  const [modelId, setModelId] = useState(item?.model_id ?? null);
  const [name, setName] = useState(item?.name ?? "");
  const [inHouse, setInHouse] = useState(item?.in_house ?? false);
  const [isDefault, setIsDefault] = useState(item?.default ?? taken.length === 0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  const models: RouterModel[] | null = offered && offered
    .filter((m) => !taken.includes(m.id))
    .map((m) => ({
      id: m.id, context_length: m.context_length, working_context_tokens: m.context_length ?? 0,
      llm: m.fitness, vision: m.fitness,
    }));

  async function save() {
    setBusy(true);
    setMessage("");
    try {
      const answer = await api<Saved>("/api/settings/chat-models", {
        method: "PUT",
        timeoutMs: SAVE_TIMEOUT_MS,
        body: { model_id: modelId, name, in_house: inHouse, default: isDefault },
      });
      if (answer.saved) {
        await onSaved();
        onClose();
        return;
      }
      setMessage(answer.result ? serverText(answer.result.message) : t("Save failed"));
    } catch (e) {
      setMessage(e instanceof Error ? e.message : t("Save failed"));
    }
    setBusy(false);
  }

  return (
    <form
      className="mt-3 flex flex-col gap-4 rounded-lg border border-border p-4"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      {!item && (
        <>
          {listError && <p role="alert" className="text-sm text-destructive">{listError}</p>}
          <RouterModelPicker
            title={t("Model of OmniRoute")}
            capability="llm"
            models={models}
            value={modelId}
            onChange={(next) => {
              setModelId(next);
              setInHouse(false); // a mark describes one model, so it does not pass on
              setMessage("");
            }}
            disabled={!models || busy}
          />
        </>
      )}
      <div className="flex max-w-md flex-col gap-1">
        <label htmlFor={`${id}-name`} className="text-sm font-medium">{t("Name that people see")}</label>
        <Input
          id={`${id}-name`}
          value={name}
          maxLength={60}
          placeholder={modelId ?? ""}
          onChange={(e) => setName(e.target.value)}
          disabled={busy}
        />
      </div>
      <div className="flex items-start gap-2">
        <input
          id={`${id}-mark`}
          type="checkbox"
          className="mt-1 shrink-0"
          checked={inHouse}
          onChange={(e) => setInHouse(e.target.checked)}
          disabled={!modelId || busy}
          aria-describedby={`${id}-hint`}
        />
        <div>
          <label htmlFor={`${id}-mark`} className="text-sm font-medium">{t("This model runs on our own servers")}</label>
          <p id={`${id}-hint`} className="text-xs text-muted-foreground">
            {t("People then see the label “Internal” and use the model for contracts and personnel files.")}{" "}
            {t("Arkon cannot see where OmniRoute sends a request. Choose a fixed local model, not a combined one that can switch to a public model.")}
          </p>
        </div>
      </div>
      <div className="flex items-start gap-2">
        <input
          id={`${id}-default`}
          type="checkbox"
          className="mt-1 shrink-0"
          checked={isDefault}
          onChange={(e) => setIsDefault(e.target.checked)}
          disabled={busy || item?.default}
        />
        <label htmlFor={`${id}-default`} className="text-sm font-medium">{t("Preselect it for new conversations")}</label>
      </div>
      {message && <p role="alert" className="text-sm text-destructive">{message}</p>}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" size="lg" disabled={busy || !modelId}>
          {busy ? t("Testing and saving…") : t("Test and save")}
        </Button>
        <Button type="button" variant="ghost" size="lg" onClick={onClose} disabled={busy}>{t("Cancel")}</Button>
        {busy && (
          <p className="text-xs text-muted-foreground">
            {t("This can take a few minutes, because a long text is sent.")}
          </p>
        )}
      </div>
    </form>
  );
}

export function ChatModelsCard({ revision }: { revision: number }) {
  const { t } = useI18n();
  const searchId = useId();
  const [current, setCurrent] = useState<Current | null>(null);
  const [offered, setOffered] = useState<OfferedModel[] | null>(null);
  const [usage, setUsage] = useState<Usage[]>([]);
  const [error, setError] = useState("");
  const [listError, setListError] = useState("");
  const [open, setOpen] = useState<string | null>(null); // model id, or "" for a new one
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const shown = await api<Current>("/api/settings/chat-models");
      setCurrent(shown);
      setError("");
      return shown;
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Action failed"));
      return null;
    }
  }, [t]);

  useEffect(() => {
    let stale = false;
    async function start() {
      const shown = await load();
      if (!shown?.base_url || stale) return;
      api<{ models: Usage[] }>("/api/settings/chat-models/usage").then(
        (found) => !stale && setUsage(found.models),
        () => undefined, // the card works without the numbers
      );
      try {
        const answer = await api<{ models: OfferedModel[] }>("/api/settings/chat-models/offered");
        if (stale) return;
        setOffered(answer.models);
        setListError("");
      } catch (e) {
        if (!stale) setListError(e instanceof Error ? e.message : t("Failed to load the models"));
      }
    }
    void start();
    return () => {
      stale = true;
    };
  }, [load, revision, t]);

  async function change(path: string, options: Parameters<typeof api>[1]) {
    setBusy(true);
    try {
      await api(path, options);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Save failed"));
    } finally {
      setBusy(false);
    }
  }

  const reload = async () => {
    await load();
  };

  return (
    <section className="rounded-xl border border-border bg-card p-6 shadow-sahara">
      <div className="mb-4 flex items-center gap-3">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary/10">
          <span aria-hidden className="material-symbols-outlined text-base text-primary">forum</span>
        </div>
        <div>
          <h3 className="text-base font-semibold text-foreground">{t("Chat models")}</h3>
          <p className="text-xs text-muted-foreground">
            {t("People choose one of these models in the chat. When a model fails, the chat shows an error and never switches to another one.")}
          </p>
        </div>
      </div>

      {error && <p role="alert" className="mb-3 text-sm text-destructive">{error}</p>}
      {!current && !error && <p className="text-sm text-muted-foreground">{t("Loading…")}</p>}
      {current && !current.base_url && (
        <p className="text-sm text-muted-foreground">{t("Set up OmniRoute above first.")}</p>
      )}
      {current?.base_url && (
        <>
          {current.models.length === 0 && (
            <p className="text-sm text-muted-foreground">{t("No model yet. The chat works after you add the first one.")}</p>
          )}
          <ul className="divide-y divide-border">
            {current.models.map((item) => {
              const used = usage.find((u) => u.model_id === item.model_id);
              return (
              <li key={item.model_id} className="py-4 first:pt-0">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium">{item.name}</p>
                    {item.name !== item.model_id && (
                      <p className="break-all text-xs text-muted-foreground">{item.model_id}</p>
                    )}
                    <p className="mt-1 flex flex-wrap items-center gap-2">
                      <Badge variant={item.in_house ? "secondary" : "outline"}>
                        {item.in_house ? t("Internal||model") : t("Public||model")}
                      </Badge>
                      {item.default && <Badge variant="outline">{t("Preselected")}</Badge>}
                      {item.images && <Badge variant="outline">{t("Reads images")}</Badge>}
                      {!item.ready && <Badge variant="destructive">{t("Test again")}</Badge>}
                    </p>
                    {used && (
                      <p className="mt-1 text-xs text-muted-foreground">
                        {t("Last 30 days: {answers} answers, {good} rated right, {bad} rated wrong, {failed} failed.", {
                          answers: used.answers, good: used.good, bad: used.bad, failed: used.failed,
                        })}
                      </p>
                    )}
                    {!item.tools && (
                      <p className="mt-1 text-xs text-muted-foreground">
                        {t("This model cannot call tools, so the chat searches only once for each question.")}
                      </p>
                    )}
                  </div>
                  <div className="flex gap-2">
                    <Button
                      variant="outline"
                      aria-expanded={open === item.model_id}
                      onClick={() => setOpen(open === item.model_id ? null : item.model_id)}
                    >
                      {item.ready ? t("Edit") : t("Test again")}
                    </Button>
                    <Button
                      variant="ghost"
                      disabled={busy}
                      onClick={() =>
                        change(`/api/settings/chat-models?model_id=${encodeURIComponent(item.model_id)}`, { method: "DELETE" })
                      }
                    >
                      {t("Remove the model")}
                    </Button>
                  </div>
                </div>
                {open === item.model_id && (
                  <ModelForm
                    item={item} taken={[]} offered={offered} listError={listError}
                    onSaved={reload} onClose={() => setOpen(null)}
                  />
                )}
              </li>
              );
            })}
          </ul>
          {open === "" ? (
            <ModelForm
              taken={current.models.map((m) => m.model_id)} offered={offered} listError={listError}
              onSaved={reload} onClose={() => setOpen(null)}
            />
          ) : (
            <Button variant="outline" className="mt-3" onClick={() => setOpen("")}>{t("Add a model")}</Button>
          )}
          {current.search.model_id && (
            <div className="mt-4 flex items-start gap-2 border-t border-border pt-4">
              <input
                id={searchId}
                type="checkbox"
                className="mt-1 shrink-0"
                checked={current.search.in_house}
                onChange={(e) =>
                  change("/api/settings/chat-models/search", { method: "PUT", body: { in_house: e.target.checked } })
                }
                disabled={busy}
                aria-describedby={`${searchId}-hint`}
              />
              <div className="min-w-0">
                <label htmlFor={searchId} className="text-sm font-medium">
                  {t("The search model runs on our own servers")}
                </label>
                <p className="break-all text-sm">{current.search.model_id}</p>
                <p id={`${searchId}-hint`} className="text-xs text-muted-foreground">
                  {t("Without this mark, conversations with files and an internal model search by words only, not by meaning.")}
                </p>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
