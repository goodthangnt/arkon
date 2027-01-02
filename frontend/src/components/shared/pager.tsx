"use client";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n/provider";

/** Page buttons below a list. Shows nothing for a single page. */
export function Pager({ page, totalPages, onPageChange }: {
  page: number;
  totalPages: number;
  onPageChange: (page: number) => void;
}) {
  const { t } = useI18n();
  if (totalPages <= 1) return null;

  const shown = Math.min(totalPages, 7);
  const first = Math.max(1, Math.min(page - 3, totalPages - shown + 1));

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 mt-3">
      <span className="text-xs text-muted-foreground">
        {t("Page {page} of {total}", { page, total: totalPages })}
      </span>
      <div className="flex flex-wrap items-center gap-1">
        <Button
          variant="outline"
          size="sm"
          aria-label={t("Previous page")}
          disabled={page <= 1}
          onClick={() => onPageChange(page - 1)}
          className="h-8 px-2.5"
        >
          <span aria-hidden="true" className="material-symbols-outlined text-sm">chevron_left</span>
        </Button>
        {Array.from({ length: shown }, (_, i) => first + i).map((p) => (
          <Button
            key={p}
            variant={p === page ? "default" : "outline"}
            size="sm"
            aria-current={p === page ? "page" : undefined}
            onClick={() => onPageChange(p)}
            className={`h-8 min-w-8 px-1 text-xs ${p === page ? "bg-primary text-primary-foreground" : ""}`}
          >
            {p}
          </Button>
        ))}
        <Button
          variant="outline"
          size="sm"
          aria-label={t("Next page")}
          disabled={page >= totalPages}
          onClick={() => onPageChange(page + 1)}
          className="h-8 px-2.5"
        >
          <span aria-hidden="true" className="material-symbols-outlined text-sm">chevron_right</span>
        </Button>
      </div>
    </div>
  );
}
