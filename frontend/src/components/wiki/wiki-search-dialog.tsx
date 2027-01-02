"use client";

import React from "react";
import { useRouter } from "next/navigation";
import { ensureWikiPages, useWikiPages } from "@/lib/use-wiki-pages";
import { hideRestrictedLinks } from "@/lib/wiki-links";
import { useI18n } from "@/lib/i18n/provider";
import { WikiPageSummary } from "@/types/wiki";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { wikiTypeIcon, wikiTypeColor, wikiTypeGroupLabel } from "./wiki-type-badge";

const GROUP_ORDER = ["entity", "concept", "topic", "source"];
/** Results shown at first, and added by each "Show more". */
const STEP = 60;

function useDebounce<T>(value: T, delay: number): T {
  const [debounced, setDebounced] = React.useState(value);
  React.useEffect(() => {
    const t = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(t);
  }, [value, delay]);
  return debounced;
}

export function WikiSearchDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
}) {
  const router = useRouter();
  const { t } = useI18n();
  const { pages, loading, error } = useWikiPages();
  const [query, setQuery] = React.useState("");
  const inputRef = React.useRef<HTMLInputElement>(null);
  const debouncedQuery = useDebounce(query, 120);
  const [shown, setShown] = React.useState({ query: "", count: STEP });
  const count = shown.query === debouncedQuery ? shown.count : STEP;

  React.useEffect(() => {
    if (open) {
      ensureWikiPages();
      setTimeout(() => inputRef.current?.focus(), 50);
    } else {
      setQuery("");
    }
  }, [open]);

  const filtered = React.useMemo(() => {
    if (!debouncedQuery) return pages.filter((p) => p.page_type !== "index" && p.page_type !== "log");
    const q = debouncedQuery.toLowerCase();
    return pages.filter(
      (p) =>
        p.page_type !== "index" &&
        p.page_type !== "log" &&
        (p.title.toLowerCase().includes(q) ||
          p.slug.toLowerCase().includes(q) ||
          p.summary.toLowerCase().includes(q))
    );
  }, [pages, debouncedQuery]);

  const grouped = React.useMemo(() => {
    const map = new Map<string, WikiPageSummary[]>();
    for (const p of filtered.slice(0, count)) {
      if (!map.has(p.page_type)) map.set(p.page_type, []);
      map.get(p.page_type)!.push(p);
    }
    return map;
  }, [filtered, count]);

  const navigate = (page: WikiPageSummary) => {
    // The same slug can exist in several departments
    router.push(`/wiki/${page.slug}${page.scope_id ? `?scopeType=${page.scope_type}&scopeId=${page.scope_id}` : ""}`);
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg p-0 overflow-hidden gap-0">
        {/* Search input */}
        <div className="flex items-center gap-3 px-4 py-3 border-b border-border">
          <span className="material-symbols-outlined text-muted-foreground text-base">
            search
          </span>
          <input
            ref={inputRef}
            type="text"
            placeholder={t("Search wiki pages...")}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") onOpenChange(false);
            }}
            className="flex-1 text-sm bg-transparent outline-none text-foreground placeholder:text-muted-foreground"
          />
          {query && (
            <button onClick={() => setQuery("")} className="text-muted-foreground hover:text-foreground">
              <span className="material-symbols-outlined text-base">close</span>
            </button>
          )}
        </div>

        {/* Results */}
        <div className="max-h-96 overflow-y-auto py-2">
          {filtered.length === 0 ? (
            <p className="text-sm text-muted-foreground px-4 py-6 text-center">
              {loading ? t("Loading...") : error ?? (query ? t("No pages match your search.") : t("No pages yet."))}
            </p>
          ) : (
            GROUP_ORDER.filter((type) => grouped.has(type)).map((type) => (
              <div key={type} className="mb-1">
                <div className="flex items-center gap-2 px-4 py-1.5">
                  <span
                    className="material-symbols-outlined"
                    style={{ color: wikiTypeColor(type), fontSize: 13 }}
                  >
                    {wikiTypeIcon(type)}
                  </span>
                  <span className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">
                    {t(wikiTypeGroupLabel(type))}
                  </span>
                </div>
                {grouped.get(type)!.map((page) => (
                  <button
                    key={`${page.slug}:${page.scope_id ?? ""}`}
                    onClick={() => navigate(page)}
                    className="w-full flex items-start gap-3 px-4 py-2 hover:bg-accent/50 transition-colors text-left"
                  >
                    <div className="flex-1 min-w-0">
                      <p className="text-sm font-medium text-foreground truncate">
                        {page.title}
                      </p>
                      {page.summary && (
                        <p className="text-xs text-muted-foreground truncate mt-0.5">
                          {hideRestrictedLinks(page.summary)}
                        </p>
                      )}
                    </div>
                    <span className="text-xs text-muted-foreground mt-0.5 max-w-[45%] text-right break-words">
                      {page.slug}
                      {page.scope_name && <span className="block">{page.scope_name}</span>}
                    </span>
                  </button>
                ))}
              </div>
            ))
          )}
          {filtered.length > count && (
            <div className="flex justify-center py-2">
              <Button variant="outline" size="sm" onClick={() => setShown({ query: debouncedQuery, count: count + STEP })}>
                {t("Show more")}
              </Button>
            </div>
          )}
        </div>

        <div className="border-t border-border px-4 py-2 flex items-center gap-4 text-xs text-muted-foreground">
          <span className="flex items-center gap-1">
            <kbd className="px-1 py-0.5 rounded border border-border font-mono text-xs">↵</kbd>
            {t("navigate||open the page")}
          </span>
          <span className="flex items-center gap-1">
            <kbd className="px-1 py-0.5 rounded border border-border font-mono text-xs">Esc</kbd>
            {t("close")}
          </span>
          <span className="ml-auto">
            {filtered.length === 1
              ? t("{n} page", { n: filtered.length })
              : t("{n} pages", { n: filtered.length })}
          </span>
        </div>
      </DialogContent>
    </Dialog>
  );
}
