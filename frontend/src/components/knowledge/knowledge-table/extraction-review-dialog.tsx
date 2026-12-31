"use client";

import React from "react";
import { api } from "@/lib/api";
import { useI18n, type I18n } from "@/lib/i18n/provider";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Source } from "./types";

function formatTokens(tokens: number, formatNumber: I18n["formatNumber"]): string {
  const fixed = (value: number, digits: number) =>
    formatNumber(value, { minimumFractionDigits: digits, maximumFractionDigits: digits, useGrouping: false });
  if (tokens >= 1_000_000) return `${fixed(tokens / 1_000_000, 2)}M`;
  if (tokens >= 1_000) return `${fixed(tokens / 1_000, 0)}K`;
  return tokens.toString();
}

// Mirror of backend writer.py constants (Tier 1 values).
const BUDGET_RATIO = 0.85;
const KNOWN_CONTEXTS: { name: string; tokens: number }[] = [
  // i18n-ignore: names of models
  { name: "Claude 4 / Gemini 3 / GPT-5 (1M)", tokens: 1_000_000 },
  { name: "GPT-4o / GPT-4-turbo (128K)", tokens: 128_000 },
];

export function ExtractionReviewDialog({
  source,
  onClose,
  onDone,
}: {
  source: Source;
  onClose: () => void;
  onDone: () => void;
}) {
  const { t, formatNumber } = useI18n();
  const [submitting, setSubmitting] = React.useState<"approve" | "cancel" | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [confirmCancel, setConfirmCancel] = React.useState(false);

  const tokens = source.extracted_token_count ?? 0;
  const pages = source.page_count ?? 0;
  const images = source.image_count ?? 0;

  const handleApprove = async () => {
    setSubmitting("approve");
    setError(null);
    try {
      await api(`/api/sources/${source.id}/approve-extraction`, { method: "POST" });
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to approve"));
      setSubmitting(null);
    }
  };

  const handleCancel = async () => {
    if (!confirmCancel) {
      setConfirmCancel(true);
      return;
    }
    setSubmitting("cancel");
    setError(null);
    try {
      await api(`/api/sources/${source.id}`, { method: "DELETE" });
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to cancel"));
      setSubmitting(null);
    }
  };

  return (
    <Dialog open onOpenChange={(v) => { if (!v) onClose(); }}>
      <DialogContent className="sm:max-w-[560px]">
        <DialogHeader>
          <DialogTitle className="text-lg font-heading flex items-center gap-2">
            <span className="material-symbols-outlined text-orange-500">scale</span>
            {t("Review document size")}
          </DialogTitle>
        </DialogHeader>

        <div className="text-sm text-muted-foreground mb-3">
          {t("This document is larger than the auto-approve threshold. Review the extraction stats before spending AI tokens on ingestion.")}
        </div>

        <div className="rounded-xl border border-border p-4 mb-3">
          <div className="font-medium truncate mb-3">
            {source.title || source.file_name}
          </div>
          <div className="grid grid-cols-3 gap-3 text-center">
            <div>
              <div className="text-2xl font-mono font-semibold">{formatTokens(tokens, formatNumber)}</div>
              <div className="text-xs text-muted-foreground">{t("tokens")}</div>
            </div>
            <div>
              <div className="text-2xl font-mono font-semibold">{pages}</div>
              <div className="text-xs text-muted-foreground">{t("pages")}</div>
            </div>
            <div>
              <div className="text-2xl font-mono font-semibold">{images}</div>
              <div className="text-xs text-muted-foreground">{t("images")}</div>
            </div>
          </div>
        </div>

        <div className="rounded-xl bg-muted/30 p-3 mb-4 text-sm">
          <div className="font-medium mb-2">{t("Fits in context (at 85% budget):")}</div>
          <div className="flex flex-col gap-1">
            {KNOWN_CONTEXTS.map((c) => {
              const budget = Math.round(c.tokens * BUDGET_RATIO);
              const fits = tokens <= budget;
              return (
                <div key={c.name} className="flex items-center gap-2">
                  <span
                    className={`material-symbols-outlined text-base ${fits ? "text-green-500" : "text-orange-500"
                      }`}
                  >
                    {fits ? "check_circle" : "warning"}
                  </span>
                  <span className="text-xs">
                    {t("{name} — budget ~{budget} tokens", { name: c.name, budget: formatTokens(budget, formatNumber) })}
                  </span>
                </div>
              );
            })}
          </div>
          {tokens > KNOWN_CONTEXTS[0].tokens * BUDGET_RATIO && (
            <div className="mt-2 text-xs text-muted-foreground italic">
              {t("Multi-pass writer will split the doc across multiple LLM calls.")}
            </div>
          )}
        </div>

        {error && (
          <div className="mb-3 text-sm text-destructive bg-destructive/10 px-3 py-2 rounded-lg">
            {error}
          </div>
        )}

        <div className="flex justify-end gap-2">
          <Button
            variant="outline"
            onClick={handleCancel}
            disabled={submitting !== null}
            className={confirmCancel ? "border-destructive text-destructive" : ""}
          >
            {submitting === "cancel"
              ? t("Deleting…")
              : confirmCancel
                ? t("Click again to confirm delete")
                : t("Cancel & delete")}
          </Button>
          <Button
            onClick={handleApprove}
            disabled={submitting !== null}
          >
            {submitting === "approve" ? t("Starting…") : t("Approve & process")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
