"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/shared/empty-state";
import { useI18n } from "@/lib/i18n/provider";

type KnowledgeType = {
  id: string;
  slug: string;
  name: string;
  color: string;
  description?: string;
  sort_order: number;
  source_count?: number;
};

type Props = {
  types: KnowledgeType[];
  loading: boolean;
  onEdit: (type: KnowledgeType) => void;
  onRefresh: () => void;
};

export function KnowledgeTypeCards({ types, loading, onEdit, onRefresh }: Props) {
  const { t } = useI18n();
  const [error, setError] = useState("");
  const handleDelete = async (id: string) => {
    if (!confirm(t("Delete this knowledge type? The rights that people have for it are removed too."))) return;
    setError("");
    try {
      await api(`/api/knowledge-types/${id}`, { method: "DELETE" });
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to delete"));
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-16">
        <span className="material-symbols-outlined text-3xl text-muted-foreground animate-spin">
          progress_activity
        </span>
      </div>
    );
  }

  if (types.length === 0) {
    return (
      <EmptyState
        icon="category"
        title={t("No knowledge types")}
        description={t("Create types to categorize your documents")}
      />
    );
  }

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
      {error && (
        <p role="alert" className="col-span-full text-destructive text-sm bg-destructive/10 px-3 py-2 rounded-lg">{error}</p>
      )}
      {types.map((type) => (
        <div
          key={type.id}
          className="bg-card rounded-xl p-5 border border-border shadow-sahara hover:border-primary/30 transition-colors"
        >
          <div className="flex items-start justify-between mb-3">
            <div className="flex items-center gap-3">
              <span
                className="w-4 h-4 rounded-full shrink-0"
                style={{ backgroundColor: type.color }}
              />
              <div>
                <h3 className="text-sm font-semibold text-foreground">{type.name}</h3>
                <p className="text-xs text-muted-foreground font-mono">{type.slug}</p>
              </div>
            </div>
            {type.source_count !== undefined && (
              <span className="text-xs text-muted-foreground bg-secondary px-2 py-0.5 rounded-full whitespace-nowrap">
                {type.source_count === 1
                  ? t("{n} doc", { n: type.source_count })
                  : t("{n} docs", { n: type.source_count })}
              </span>
            )}
          </div>

          {type.description && (
            <p className="text-xs text-muted-foreground mb-3 line-clamp-2">
              {type.description}
            </p>
          )}

          <div className="flex gap-2 pt-2 border-t border-border">
            <Button variant="ghost" size="sm" onClick={() => onEdit(type)} className="text-xs">
              <span className="material-symbols-outlined text-sm mr-1">edit</span>
              {t("Edit")}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => handleDelete(type.id)}
              className="text-xs text-destructive hover:text-destructive"
            >
              <span className="material-symbols-outlined text-sm mr-1">delete</span>
              {t("Delete")}
            </Button>
          </div>
        </div>
      ))}
    </div>
  );
}
