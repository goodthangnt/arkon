"use client";

import { useId, useState } from "react";
import { Input } from "@/components/ui/input";
import { useI18n } from "@/lib/i18n/provider";

export type Usability = { usable: boolean; reason: string | null };

export type RouterModel = {
  id: string;
  context_length: number | null;
  working_context_tokens: number;
  llm: Usability;
  vision: Usability;
};

/** Suitable models first, then those with a warning, then the unsuitable ones. */
function rank({ usable, reason }: Usability): number {
  return usable ? (reason ? 1 : 0) : 2;
}

export function RouterModelPicker({
  title,
  capability,
  models,
  value,
  onChange,
  disabled,
}: {
  title: string;
  capability: "llm" | "vision";
  models: RouterModel[] | null; // null while the list is not known
  value: string | null;
  onChange: (id: string) => void;
  disabled: boolean;
}) {
  const { t, serverText, formatNumber } = useI18n();
  const name = useId();
  const [filter, setFilter] = useState("");
  const [showUnsuitable, setShowUnsuitable] = useState(false);

  const current = models?.find((m) => m.id === value);
  const words = filter.toLowerCase().split(/\s+/).filter(Boolean);
  const others = (models ?? [])
    .filter((m) => m.id !== value && (showUnsuitable || m[capability].usable))
    .filter((m) => words.every((word) => m.id.toLowerCase().includes(word)))
    .sort((a, b) => rank(a[capability]) - rank(b[capability]) || a.id.localeCompare(b.id));
  const unsuitable = (models ?? []).filter((m) => !m[capability].usable).length;

  function contextText(model: RouterModel): string {
    const used = formatNumber(model.working_context_tokens);
    if (!model.context_length) return "";
    return model.context_length === model.working_context_tokens
      ? t("{used} tokens", { used })
      : t("{reported} tokens, Arkon uses {used}", { reported: formatNumber(model.context_length), used });
  }

  function option(id: string, model: RouterModel | undefined) {
    const { usable, reason } = model?.[capability] ?? { usable: true, reason: null };
    const checked = id === value;
    return (
      <label
        key={id}
        className={`flex items-start gap-2 px-3 py-2 text-sm ${checked ? "bg-primary/5" : ""} ${
          usable && !disabled ? "cursor-pointer hover:bg-accent/30" : "opacity-60"
        }`}
      >
        <input
          type="radio"
          name={name}
          value={id}
          checked={checked}
          onChange={() => onChange(id)}
          disabled={disabled || !usable}
          className="mt-1 shrink-0"
        />
        <span className="min-w-0">
          <span className="block break-all font-medium">{id}</span>
          {model && capability === "llm" && (
            <span className="block text-xs text-muted-foreground">{contextText(model)}</span>
          )}
          {models && !model && (
            <span className="block text-xs text-amber-700 dark:text-amber-400">{t("Not in the list of OmniRoute. The test shows whether it works.")}</span>
          )}
          {reason && (
            <span className="block text-xs text-amber-700 dark:text-amber-400">{serverText(reason)}</span>
          )}
        </span>
      </label>
    );
  }

  return (
    <fieldset className="flex min-w-0 flex-col gap-2">
      <legend className="mb-2 text-sm font-medium">{title}</legend>
      <Input
        type="search"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        placeholder={t("Search models...")}
        aria-label={t("Search models...")}
        disabled={disabled}
        className="bg-background"
      />
      <div className="max-h-64 overflow-y-auto rounded-lg border border-border">
        {value && option(value, current)}
        {others.map((model) => option(model.id, model))}
        {!value && others.length === 0 && (
          <p className="px-3 py-2 text-xs text-muted-foreground">
            {models ? t("No matching model") : t("The model list is not loaded.")}
          </p>
        )}
      </div>
      {unsuitable > 0 && (
        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <input
            type="checkbox"
            checked={showUnsuitable}
            onChange={(e) => setShowUnsuitable(e.target.checked)}
          />
          {t("Show unsuitable models ({n})", { n: unsuitable })}
        </label>
      )}
    </fieldset>
  );
}
