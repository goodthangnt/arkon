"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";

type Styles = {
  skills: { id: string; name: string; offered: boolean }[];
  departments: { id: string; name: string; style_id: string | null; model_id: string | null }[];
};
type Model = { model_id: string; name: string; in_house: boolean };

const SELECT = "w-full min-w-0 rounded-md border border-border bg-card px-2 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60";

export function ChatStylesCard() {
  const { t } = useI18n();
  const [current, setCurrent] = useState<Styles | null>(null);
  const [models, setModels] = useState<Model[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const loadModels = useCallback(async () => {
    setModels((await api<{ models: Model[] }>("/api/settings/chat-models")).models);
  }, []);

  useEffect(() => {
    async function start() {
      try {
        const [styles] = await Promise.all([api<Styles>("/api/settings/chat-styles"), loadModels()]);
        setCurrent(styles);
      } catch (e) {
        setError(e instanceof Error ? e.message : t("Action failed"));
      }
    }
    void start();
  }, [loadModels, t]);

  async function save(path: string, body: object) {
    setBusy(true);
    setError("");
    try {
      setCurrent(await api<Styles>(`/api/settings/chat-styles/${path}`, { method: "PUT", body }));
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Save failed"));
    } finally {
      setBusy(false);
    }
  }

  const offered = current?.skills.filter((s) => s.offered) ?? [];

  return (
    <section className="rounded-xl border border-border bg-card p-6 shadow-sahara">
      <div className="mb-4 flex items-center gap-3">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary/10">
          <span aria-hidden className="material-symbols-outlined text-base text-primary">edit_note</span>
        </div>
        <div>
          <h3 className="text-base font-semibold text-foreground">{t("Answer styles of the chat")}</h3>
          <p className="text-xs text-muted-foreground">
            {t("An answer style is a skill whose text goes with every question, for example what an answer about prices must contain. People choose it next to the AI model.")}
          </p>
        </div>
      </div>

      {error && <p role="alert" className="mb-3 text-sm text-destructive">{error}</p>}
      {!current && !error && <p className="text-sm text-muted-foreground">{t("Loading…")}</p>}
      {current && (
        <>
          <h4 className="mb-2 text-sm font-medium">{t("Skills offered as an answer style")}</h4>
          {current.skills.length === 0 && (
            <p className="text-sm text-muted-foreground">{t("No skill yet. Upload one on the Skills page first.")}</p>
          )}
          <ul className="grid gap-2 sm:grid-cols-2">
            {current.skills.map((skill) => (
              <li key={skill.id}>
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="checkbox" className="mt-1 shrink-0" checked={skill.offered} disabled={busy}
                    onChange={(e) => void save(`skills/${skill.id}`, { offered: e.target.checked })}
                  />
                  <span className="min-w-0 break-words">{skill.name}</span>
                </label>
              </li>
            ))}
          </ul>

          <h4 className="mt-5 text-sm font-medium">{t("Preselected for each department")}</h4>
          <p className="mb-3 text-xs text-muted-foreground">
            {t("Applies to new conversations of the members. They can choose something else. A style is preselected only for people who may see its skill.")}
          </p>
          <ul className="divide-y divide-border">
            {current.departments.map((department) => {
              const change = (next: Partial<typeof department>) =>
                void save(`departments/${department.id}`, {
                  style_id: department.style_id, model_id: department.model_id, ...next,
                });
              const gone = department.model_id && !models.some((m) => m.model_id === department.model_id);
              return (
                <li key={department.id} className="grid items-center gap-2 py-2.5 sm:grid-cols-3">
                  <span className="min-w-0 break-words text-sm">{department.name}</span>
                  <select
                    aria-label={t("Answer style for {department}", { department: department.name })}
                    className={SELECT} disabled={busy} value={department.style_id ?? ""}
                    onChange={(e) => change({ style_id: e.target.value || null })}
                  >
                    <option value="">{t("General answer")}</option>
                    {offered.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                  </select>
                  <select
                    aria-label={t("AI model for {department}", { department: department.name })}
                    className={SELECT} disabled={busy} value={gone ? "" : department.model_id ?? ""}
                    onFocus={() => void loadModels().catch(() => undefined)} // the card above can change the list
                    onChange={(e) => change({ model_id: e.target.value || null })}
                  >
                    <option value="">{t("The preselected chat model")}</option>
                    {models.map((m) => (
                      <option key={m.model_id} value={m.model_id}>
                        {m.name} ({m.in_house ? t("Internal||model") : t("Public||model")})
                      </option>
                    ))}
                  </select>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </section>
  );
}
