"use client";

import React from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/shared/empty-state";
import { useAuth } from "@/lib/auth";

import { KnowledgeType, Department, Source } from "./types";
import { fileIcons, getFileExt } from "./utils";
import { StatusDot } from "./status-dot";
import { EditSourceDialog } from "./edit-source-dialog";
import { PlanReviewDialog } from "./plan-review-dialog";
import { ExtractionReviewDialog } from "./extraction-review-dialog";
import { UploadReviewDialog } from "./upload-review-dialog";

type Props = {
  sources: Source[];
  types: KnowledgeType[];
  departments: Department[];
  loading: boolean;
  onRefresh: () => void;
  page: number;
  totalPages: number;
  total: number;
  onPageChange: (page: number) => void;
  search: string;
  onSearch: (q: string) => void;
  /** Shows only documents in this state. */
  status: string | null;
  /** How many documents the person sees in each state that somebody must act on. */
  waiting: Record<string, number>;
  onStatusChange: (status: string | null) => void;
};

export function KnowledgeTable({
  sources,
  types,
  departments,
  loading,
  onRefresh,
  page,
  totalPages,
  total,
  onPageChange,
  search,
  onSearch,
  status,
  waiting,
  onStatusChange,
}: Props) {
  const { t, label, formatDate } = useI18n();
  const { canAddDocument } = useAuth();
  const [actionError, setActionError] = React.useState<string | null>(null);
  const [editSource, setEditSource] = React.useState<Source | null>(null);
  const [reviewPlanSource, setReviewPlanSource] = React.useState<Source | null>(null);
  const [reviewExtractionSource, setReviewExtractionSource] = React.useState<Source | null>(null);
  const [reviewUpload, setReviewUpload] = React.useState<Source | null>(null);
  const [retryingIds, setRetryingIds] = React.useState<Set<string>>(new Set());
  const [searchInput, setSearchInput] = React.useState(search);
  const router = useRouter();

  const handleDelete = async (id: string) => {
    if (!confirm(t("Delete this document? This cannot be undone."))) return;
    setActionError(null);
    try {
      await api(`/api/sources/${id}`, { method: "DELETE" });
      onRefresh();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : t("Failed to delete"));
    }
  };

  const handleRetry = async (id: string) => {
    setActionError(null);
    setRetryingIds((prev) => new Set(prev).add(id));
    try {
      await api(`/api/sources/${id}/retry`, { method: "POST" });
      onRefresh();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : t("Failed to retry"));
    } finally {
      setRetryingIds((prev) => { const s = new Set(prev); s.delete(id); return s; });
    }
  };

  const handleResubmit = async (id: string) => {
    setActionError(null);
    try {
      await api(`/api/sources/${id}/resubmit`, { method: "POST" });
      onRefresh();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : t("Action failed"));
    }
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    onSearch(searchInput);
  };

  return (
    <div className="flex flex-col gap-2">
      {actionError && (
        <div className="text-sm text-destructive bg-destructive/10 px-4 py-2 rounded-lg flex items-center gap-2 mb-2">
          <span className="material-symbols-outlined text-base">error</span>
          {actionError}
        </div>
      )}

      {/* Search bar + stats */}
      <div className="flex items-center justify-between mb-2">
        <form onSubmit={handleSearchSubmit} className="flex items-center gap-2">
          <div className="relative">
            <span className="material-symbols-outlined text-sm text-muted-foreground absolute left-3 top-1/2 -translate-y-1/2">
              search
            </span>
            <input
              type="text"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder={t("Search documents...")}
              className="h-9 pl-9 pr-3 text-sm rounded-lg border border-border bg-background focus:outline-none focus:ring-2 focus:ring-primary/30 focus:border-primary/50 w-[260px] placeholder:text-muted-foreground/60"
            />
            {searchInput && (
              <button
                type="button"
                onClick={() => { setSearchInput(""); onSearch(""); }}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
              >
                <span className="material-symbols-outlined text-sm">close</span>
              </button>
            )}
          </div>
        </form>
        <span className="text-xs text-muted-foreground tabular-nums">
          {total === 1 ? t("{n} document", { n: total }) : t("{n} documents", { n: total })}
        </span>
      </div>

      <div className="flex flex-wrap gap-2 empty:hidden">
        {Object.entries(waiting).filter(([state, n]) => n > 0 || state === status).map(([state, n]) => (
          <button
            key={state}
            type="button"
            aria-pressed={state === status}
            onClick={() => onStatusChange(state === status ? null : state)}
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
              state === status ? "border-primary bg-primary/10 text-primary" : "border-border hover:bg-secondary/50"
            }`}
          >
            {label("sourceStatus", state)}
            <span className="tabular-nums">({n})</span>
            {state === status && <span aria-hidden="true" className="material-symbols-outlined" style={{ fontSize: 14 }}>close</span>}
          </button>
        ))}
      </div>

      {/* Table */}
      <div className="bg-card rounded-xl border border-border shadow-sahara overflow-hidden">
        {loading ? (
          <div className="flex items-center justify-center py-16">
            <span className="material-symbols-outlined text-3xl text-muted-foreground animate-spin">
              progress_activity
            </span>
          </div>
        ) : sources.length === 0 ? (
          <EmptyState
            icon="cloud_upload"
            title={search ? t("No results found") : t("No documents found")}
            description={status && !search ? t("No documents are in this state.") : search ? t("No documents matching \"{query}\"", { query: search }) : canAddDocument ? t("Upload documents to start building your knowledge base.") : t("There are no documents that you have access to.")}
          />
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground">{t("Document")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground">{t("Category||column")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground">{t("Department")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground">{t("Pages||number of pages")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground">{t("Wiki")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground">{t("Contributed By")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground">{t("Status")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground">{t("Created")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-semibold text-muted-foreground text-right w-[60px]"></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sources.map((source) => (
                <TableRow key={source.id} className="group hover:bg-secondary/30 transition-colors">
                  {/* Document name + icon */}
                  <TableCell>
                    <div className="flex items-center gap-2.5">
                      <span className="material-symbols-outlined text-muted-foreground" style={{ fontSize: 18 }}>
                        {fileIcons[getFileExt(source)] || (source.source_type === "url" ? "link" : "description")}
                      </span>
                      <div className="min-w-0">
                        <Link href={`/wiki/source/${source.id}`} className="text-sm font-medium text-foreground truncate max-w-[280px] hover:text-primary hover:underline transition-colors">{source.title}</Link>
                        {source.file_name && source.file_name !== source.title && (
                          <p className="text-[10px] text-muted-foreground truncate max-w-[280px]">{source.file_name}</p>
                        )}
                      </div>
                    </div>
                  </TableCell>

                  {/* Category (Knowledge Type) */}
                  <TableCell>
                    <div className="flex flex-wrap items-center gap-1">
                      {source.knowledge_type_name ? (
                        <Badge
                          variant="outline"
                          className="text-[10px] font-medium h-5 px-2"
                          style={{
                            borderColor: source.knowledge_type_color,
                            color: source.knowledge_type_color,
                          }}
                        >
                          {source.knowledge_type_name}
                        </Badge>
                      ) : (
                        <span className="text-xs text-muted-foreground/50">—</span>
                      )}
                      {source.preserve_verbatim && (
                        <Badge
                          variant="secondary"
                          className="text-[10px] font-medium h-5 px-2"
                          title={t("Keep verbatim — skip wiki generation")}
                        >
                          {t("Verbatim")}
                        </Badge>
                      )}
                    </div>
                  </TableCell>

                  {/* Department(s) */}
                  <TableCell>
                    {source.department_names && source.department_names.length > 0 ? (
                      <div className="flex flex-wrap gap-1">
                        {source.department_names.map((name, i) => (
                          <span key={i} className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-secondary text-secondary-foreground">
                            {name}
                          </span>
                        ))}
                      </div>
                    ) : (
                      <span className="text-xs text-muted-foreground/50 italic">{t("Administrators only")}</span>
                    )}
                  </TableCell>

                  {/* Page count */}
                  <TableCell>
                    <span className="text-xs text-muted-foreground tabular-nums">
                      {source.page_count ?? "—"}
                    </span>
                  </TableCell>

                  {/* Wiki page count */}
                  <TableCell>
                    {(source.wiki_page_count ?? 0) > 0 ? (
                      <span className="text-xs text-foreground tabular-nums">
                        {source.wiki_page_count}
                      </span>
                    ) : (
                      <span className="text-xs text-muted-foreground/50">—</span>
                    )}
                  </TableCell>

                  {/* Contributed by */}
                  <TableCell>
                    {source.contributed_by_name ? (
                      <span className="text-xs text-muted-foreground">{source.contributed_by_name}</span>
                    ) : (
                      <span className="text-xs text-muted-foreground/50">—</span>
                    )}
                  </TableCell>

                  {/* Status */}
                  <TableCell>
                    <StatusDot source={source} />
                    {source.can_review && (
                      <Button size="sm" variant="outline" className="mt-1 h-7 text-xs" onClick={() => setReviewUpload(source)}>
                        {t("Review")}
                      </Button>
                    )}
                    {source.can_resubmit && (
                      <Button size="sm" variant="outline" className="mt-1 h-7 text-xs" onClick={() => handleResubmit(source.id)}>
                        {t("Send again")}
                      </Button>
                    )}
                  </TableCell>

                  {/* Created date */}
                  <TableCell>
                    <span className="text-xs text-muted-foreground tabular-nums">
                      {formatDate(source.created_at)}
                    </span>
                  </TableCell>

                  {/* Actions */}
                  <TableCell className="text-right">
                    <DropdownMenu>
                      <DropdownMenuTrigger className="inline-flex items-center justify-center h-7 w-7 rounded-md hover:bg-accent text-muted-foreground opacity-0 group-hover:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100 transition-opacity" aria-label={t("Actions for {name}", { name: source.title })}>
                        <span className="material-symbols-outlined text-base">more_vert</span>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem onClick={() => router.push(`/wiki/source/${source.id}`)}>
                          <span className="material-symbols-outlined mr-2" style={{ fontSize: 16 }}>visibility</span>
                          {t("View")}
                        </DropdownMenuItem>
                        {source.status === "ready" && (
                          <DropdownMenuItem
                            onClick={async () => {
                              try {
                                const detail = await api<{ download_url?: string }>(`/api/sources/${source.id}`);
                                if (detail.download_url) window.open(detail.download_url, "_blank");
                              } catch {}
                            }}
                          >
                            <span className="material-symbols-outlined mr-2" style={{ fontSize: 16 }}>cloud_download</span>
                            {t("Download")}
                          </DropdownMenuItem>
                        )}
                        {source.can_edit && (
                          <>
                            <DropdownMenuSeparator />
                            <DropdownMenuItem onClick={() => setEditSource(source)}>
                              <span className="material-symbols-outlined mr-2" style={{ fontSize: 16 }}>edit</span>
                              {t("Edit")}
                            </DropdownMenuItem>
                            {source.status === "plan_ready" && (
                              <DropdownMenuItem onClick={() => setReviewPlanSource(source)}>
                                <span className="material-symbols-outlined mr-2 text-blue-500" style={{ fontSize: 16 }}>
                                  fact_check
                                </span>
                                {t("Review Plan")}
                              </DropdownMenuItem>
                            )}
                            {source.status === "awaiting_approval" && (
                              <DropdownMenuItem onClick={() => setReviewExtractionSource(source)}>
                                <span className="material-symbols-outlined mr-2 text-orange-500" style={{ fontSize: 16 }}>
                                  scale
                                </span>
                                {t("Review Size")}
                              </DropdownMenuItem>
                            )}
                            {source.status === "error" && (
                              <DropdownMenuItem
                                onClick={() => handleRetry(source.id)}
                                disabled={retryingIds.has(source.id)}
                              >
                                <span className={`material-symbols-outlined mr-2 ${retryingIds.has(source.id) ? "animate-spin" : ""}`} style={{ fontSize: 16 }}>
                                  refresh
                                </span>
                                {retryingIds.has(source.id) ? t("Retrying...") : t("Retry")}
                              </DropdownMenuItem>
                            )}
                            <DropdownMenuSeparator />
                            <DropdownMenuItem
                              onClick={() => handleDelete(source.id)}
                              className="text-destructive"
                            >
                              <span className="material-symbols-outlined mr-2" style={{ fontSize: 16 }}>delete</span>
                              {t("Delete")}
                            </DropdownMenuItem>
                          </>
                        )}
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </div>

      {/* Pagination */}
      {totalPages > 1 && (
        <div className="flex items-center justify-between mt-3">
          <span className="text-xs text-muted-foreground">
            {t("Page {page} of {total}", { page, total: totalPages })}
          </span>
          <div className="flex items-center gap-1">
            <Button
              variant="outline"
              size="sm"
              disabled={page <= 1}
              onClick={() => onPageChange(page - 1)}
              className="h-8 px-2.5"
            >
              <span className="material-symbols-outlined text-sm">chevron_left</span>
            </Button>
            {Array.from({ length: Math.min(totalPages, 7) }, (_, i) => {
              let p: number;
              if (totalPages <= 7) {
                p = i + 1;
              } else if (page <= 4) {
                p = i + 1;
              } else if (page >= totalPages - 3) {
                p = totalPages - 6 + i;
              } else {
                p = page - 3 + i;
              }
              return (
                <Button
                  key={p}
                  variant={p === page ? "default" : "outline"}
                  size="sm"
                  onClick={() => onPageChange(p)}
                  className={`h-8 w-8 p-0 text-xs ${p === page ? "bg-primary text-primary-foreground" : ""}`}
                >
                  {p}
                </Button>
              );
            })}
            <Button
              variant="outline"
              size="sm"
              disabled={page >= totalPages}
              onClick={() => onPageChange(page + 1)}
              className="h-8 px-2.5"
            >
              <span className="material-symbols-outlined text-sm">chevron_right</span>
            </Button>
          </div>
        </div>
      )}

      {editSource && (
        <EditSourceDialog
          source={editSource}
          types={types}
          departments={departments}
          onClose={() => setEditSource(null)}
          onSaved={() => { setEditSource(null); onRefresh(); }}
        />
      )}

      {reviewPlanSource && (
        <PlanReviewDialog
          source={reviewPlanSource}
          onClose={() => setReviewPlanSource(null)}
          onDone={() => { setReviewPlanSource(null); onRefresh(); }}
        />
      )}

      {reviewUpload && (
        <UploadReviewDialog
          source={reviewUpload}
          onClose={() => { setReviewUpload(null); onRefresh(); }}
          onDone={() => { setReviewUpload(null); onRefresh(); }}
        />
      )}

      {reviewExtractionSource && (
        <ExtractionReviewDialog
          source={reviewExtractionSource}
          onClose={() => setReviewExtractionSource(null)}
          onDone={() => { setReviewExtractionSource(null); onRefresh(); }}
        />
      )}
    </div>
  );
}
