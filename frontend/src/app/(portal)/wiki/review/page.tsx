"use client";

import React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { refreshWikiPages } from "@/lib/use-wiki-pages";
import { useAuth } from "@/lib/auth";
import { msg, type Message } from "@/lib/i18n/dictionary";
import { Restricted } from "@/components/shared/restricted";
import { useI18n } from "@/lib/i18n/provider";
import { DraftResponse } from "@/types/wiki";
import { WikiDraftDiff } from "@/components/wiki/wiki-draft-diff";
import { WikiAiCheckPanel } from "@/components/wiki/wiki-ai-check-panel";
import { WikiContent } from "@/components/wiki/wiki-content";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/shared/empty-state";

/**
 * Dedicated review console — 3-pane layout for high-volume reviewers.
 *
 * Layout:
 *   [queue list] | [diff / proposed / current] | [meta + AI + actions]
 *
 * URL state:
 *   ?draft=<uuid>   selected draft (also drives detail panes)
 *   ?status=...     pending | needs_revision | approved | rejected
 *   ?mine=true      author view (drafts I authored)
 *
 * Keyboard shortcuts (focus must NOT be in a textarea/input):
 *   j / ↓     next draft
 *   k / ↑     previous draft
 *   a         approve
 *   r         open reject note
 *   c         open request-changes note
 *   Esc       cancel pending action
 *   ?         toggle shortcut help
 */

type ScopeMode = "review" | "mine";
type StatusFilter = "pending" | "needs_revision" | "approved" | "rejected";
type CenterTab = "diff" | "proposed" | "current";
type ActionMode = "approve" | "reject" | "request_changes" | null;

const STATUS_OPTIONS: StatusFilter[] = ["pending", "needs_revision", "approved", "rejected"];

const CENTER_TAB_LABELS: Record<CenterTab, Message> = {
  diff: msg("Diff"),
  proposed: msg("Proposed"),
  current: msg("Current page"),
};

const SHORTCUTS: [string, Message][] = [
  ["j / ↓", msg("Next draft")],
  ["k / ↑", msg("Previous draft")],
  ["a", msg("Approve current draft")],
  ["c", msg("Request changes (focus note)")],
  ["r", msg("Reject (focus note)")],
  // i18n-ignore: name of the key
  ["Esc", msg("Cancel pending action")],
  ["?", msg("Toggle this help")],
];

const MIN_NOTE_LENGTH = 20;
const AI_POLL_INTERVAL_MS = 3000;

function aiBadgeClass(status: string): string {
  switch (status) {
    case "passed":
      return "bg-emerald-100 dark:bg-emerald-900/40 text-emerald-700 dark:text-emerald-200";
    case "warned":
      return "bg-amber-100 dark:bg-amber-900/40 text-amber-700 dark:text-amber-200";
    case "failed":
      return "bg-rose-100 dark:bg-rose-900/40 text-rose-700 dark:text-rose-200";
    case "running":
    case "queued":
      return "bg-blue-100 dark:bg-blue-900/40 text-blue-700 dark:text-blue-200";
    default:
      return "bg-muted text-muted-foreground";
  }
}

export default function WikiReviewPage() {
  return <Restricted to="managers"><ReviewConsole /></Restricted>;
}

function ReviewConsole() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { user } = useAuth();
  const { t, label, relativeTime } = useI18n();

  const status = (searchParams.get("status") as StatusFilter) || "pending";
  const scopeMode: ScopeMode = searchParams.get("mine") === "true" ? "mine" : "review";
  const selectedId = searchParams.get("draft");
  // Client-side scope filter. Encoded as "scopeType:scopeId" (or just
  // "scopeType" for global/no-id). Empty = all scopes. Filter runs over the
  // already-loaded drafts list — no extra API call needed.
  const scopeKey = searchParams.get("scope") || "";

  const [drafts, setDrafts] = React.useState<any[]>([]); // holds branches list
  const [loading, setLoading] = React.useState(true);
  const [helpOpen, setHelpOpen] = React.useState(false);
  // Snapshot of the current page content for the active draft (loaded on demand).
  const [pageContent, setPageContent] = React.useState<string>("");
  const [pageContentLoading, setPageContentLoading] = React.useState(false);
  // Live draft snapshot (overrides list item — used to poll AI status updates).
  const [liveDraft, setLiveDraft] = React.useState<DraftResponse | null>(null);
  const [centerTab, setCenterTab] = React.useState<CenterTab>("diff");
  const [compareWithDraftId, setCompareWithDraftId] = React.useState<string>("");
  const [actionMode, setActionMode] = React.useState<ActionMode>(null);
  const [note, setNote] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const noteRef = React.useRef<HTMLTextAreaElement>(null);

  const [selectedBranch, setSelectedBranch] = React.useState<any | null>(null);
  const [branchDrafts, setBranchDrafts] = React.useState<DraftResponse[]>([]);
  const [activeDraftIdx, setActiveDraftIdx] = React.useState<number>(0);

  // ---------- URL helpers ----------

  const updateUrl = React.useCallback(
    (patch: Record<string, string | null>) => {
      const next = new URLSearchParams(searchParams.toString());
      for (const [k, v] of Object.entries(patch)) {
        if (v === null || v === "") next.delete(k);
        else next.set(k, v);
      }
      const qs = next.toString();
      router.replace(qs ? `/wiki/review?${qs}` : "/wiki/review", { scroll: false });
    },
    [router, searchParams],
  );

  // ---------- Data loading ----------

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams();
      const branchStatusMap: Record<string, string> = {
        pending: "pending_merge",
        needs_revision: "draft",
        approved: "merged",
        rejected: "closed",
      };
      const targetStatus = branchStatusMap[status] || "pending_merge";
      qs.set("status", targetStatus);
      if (scopeMode === "mine") qs.set("mine", "true");
      const rows = await api<any[]>(`/api/wiki/branches?${qs.toString()}`);
      const list = Array.isArray(rows) ? rows : [];
      setDrafts(list);
      // If current selection isn't in this list, snap to the first item.
      if (list.length > 0 && (!selectedId || !list.some((d) => d.id === selectedId))) {
        updateUrl({ draft: list[0].id });
      } else if (list.length === 0 && selectedId) {
        updateUrl({ draft: null });
      }
    } catch {
      setDrafts([]);
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status, scopeMode]);

  React.useEffect(() => {
    load();
  }, [load]);

  // ---------- Scope filter (client-side over loaded drafts) ----------

  // Unique scope options derived from the loaded drafts. Keyed as
  // "scopeType:scopeId" (or "global" for the global scope). Stable order:
  // global first, then alpha by label.
  const scopeOptions = React.useMemo(() => {
    const seen = new Map<string, { key: string; label: string }>();
    for (const d of drafts) {
      const type = d.scope_type || "global";
      const id = d.scope_id || "";
      const key = type === "global" ? "global" : `${type}:${id}`;
      if (seen.has(key)) continue;
      const scope = label("scope", type);
      seen.set(key, { key, label: type === "global" ? scope : t("Scope: {scope}", { scope }) });
    }
    const arr = Array.from(seen.values());
    arr.sort((a, b) => {
      if (a.key === "global") return -1;
      if (b.key === "global") return 1;
      return a.label.localeCompare(b.label);
    });
    return arr;
  }, [drafts, t, label]);

  const filteredDrafts = React.useMemo(() => {
    if (!scopeKey) return drafts;
    return drafts.filter((d) => {
      const type = d.scope_type || "global";
      const id = d.scope_id || "";
      const key = type === "global" ? "global" : `${type}:${id}`;
      return key === scopeKey;
    });
  }, [drafts, scopeKey]);

  // If the current selection is filtered out, snap to the first visible draft.
  React.useEffect(() => {
    if (filteredDrafts.length === 0) return;
    if (!selectedId || !filteredDrafts.some((d) => d.id === selectedId)) {
      updateUrl({ draft: filteredDrafts[0].id });
    }
    // updateUrl is stable; intentionally omit to avoid re-running on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filteredDrafts, selectedId]);

  // ---------- Active draft + page content ----------

  const activeBranch = React.useMemo(() => {
    if (!selectedId) return filteredDrafts[0] ?? null;
    return filteredDrafts.find((d) => d.id === selectedId) ?? filteredDrafts[0] ?? null;
  }, [filteredDrafts, selectedId]);

  React.useEffect(() => {
    if (!selectedId) {
      setSelectedBranch(null);
      setBranchDrafts([]);
      return;
    }
    setPageContentLoading(true);
    api<any>(`/api/wiki/branches/${selectedId}`)
      .then((b) => {
        setSelectedBranch(b);
        setBranchDrafts(b.drafts || []);
        setActiveDraftIdx(0);
      })
      .catch(() => {
        setSelectedBranch(null);
        setBranchDrafts([]);
      })
      .finally(() => {
        setPageContentLoading(false);
      });
  }, [selectedId]);

  const draft = branchDrafts[activeDraftIdx] || null;
  // A branch is merged or closed as a whole
  const canReview = branchDrafts.length > 0 && branchDrafts.every((d) => d.can_review);

  // Reset state when active draft changes.
  React.useEffect(() => {
    setLiveDraft(null);
    setActionMode(null);
    setNote("");
    setError(null);
    setCompareWithDraftId("");
    setCenterTab(draft?.draft_kind === "create" ? "proposed" : "diff");
  }, [draft?.id, draft?.draft_kind]);

  // Load the parent page's current content for the diff. Skip for create drafts.
  React.useEffect(() => {
    if (!draft || draft.draft_kind === "create" || !draft.page_slug) {
      setPageContent("");
      return;
    }
    setPageContentLoading(true);
    const qs = new URLSearchParams();
    if (draft.page_scope_type) qs.set("scope_type", draft.page_scope_type);
    if (draft.page_scope_id) qs.set("scope_id", draft.page_scope_id);
    api<{ content_md?: string }>(`/api/wiki/pages/${draft.page_slug}?${qs.toString()}`)
      .then((p) => setPageContent(p?.content_md || ""))
      .catch(() => setPageContent(""))
      .finally(() => setPageContentLoading(false));
  }, [draft?.id, draft?.draft_kind, draft?.page_slug, draft?.page_scope_type, draft?.page_scope_id]);

  // Poll AI status while pending/running.
  React.useEffect(() => {
    if (!draft) return;
    const running = draft.ai_check_status === "pending" || draft.ai_check_status === "running" || draft.ai_check_status === "queued";
    if (!running) return;
    const id = setInterval(async () => {
      try {
        const fresh = await api<DraftResponse>(`/api/wiki/drafts/${draft.id}`);
        setLiveDraft(fresh);
        if (!["pending", "running", "queued"].includes(fresh.ai_check_status)) {
          clearInterval(id);
        }
      } catch {
        /* silent */
      }
    }, AI_POLL_INTERVAL_MS);
    return () => clearInterval(id);
  }, [draft?.id, draft?.ai_check_status]);

  // ---------- Navigation between drafts ----------

  const selectIndex = React.useCallback(
    (idx: number) => {
      if (filteredDrafts.length === 0) return;
      const clamped = Math.max(0, Math.min(filteredDrafts.length - 1, idx));
      updateUrl({ draft: filteredDrafts[clamped].id });
    },
    [filteredDrafts, updateUrl],
  );

  const activeIdx = React.useMemo(
    () => (draft ? filteredDrafts.findIndex((d) => d.id === draft.id) : -1),
    [filteredDrafts, draft],
  );

  const goNext = React.useCallback(() => selectIndex(activeIdx + 1), [activeIdx, selectIndex]);
  const goPrev = React.useCallback(() => selectIndex(activeIdx - 1), [activeIdx, selectIndex]);

  // ---------- Reviewer actions ----------

  const resetForm = React.useCallback(() => {
    setActionMode(null);
    setNote("");
    setError(null);
  }, []);

  const advanceAfterAction = React.useCallback(() => {
    // Remove the just-actioned draft and pick the next one in the *visible*
    // (filtered) list — activeIdx is indexed against filteredDrafts.
    if (!draft) return;
    const nextVisible = filteredDrafts.filter((d) => d.id !== draft.id);
    setDrafts((prev) => prev.filter((d) => d.id !== draft.id));
    if (nextVisible.length === 0) {
      updateUrl({ draft: null });
    } else {
      const nextIdx = Math.min(activeIdx, nextVisible.length - 1);
      updateUrl({ draft: nextVisible[nextIdx].id });
    }
    resetForm();
  }, [draft, filteredDrafts, activeIdx, updateUrl, resetForm]);

  const handleApprove = React.useCallback(async () => {
    if (!selectedBranch) return;
    setBusy(true);
    setError(null);
    try {
      await api(`/api/wiki/branches/${selectedBranch.id}/merge`, {
        method: "POST",
        body: { reviewer_note: note || undefined },
      });
      refreshWikiPages();
      advanceAfterAction();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to merge the branch"));
    } finally {
      setBusy(false);
    }
  }, [selectedBranch, note, advanceAfterAction, t]);

  const handleNoteSubmit = React.useCallback(async () => {
    if (!selectedBranch || !actionMode || actionMode === "approve") return;
    if (note.trim().length < MIN_NOTE_LENGTH) {
      setError(t("Enter at least {n} characters.", { n: MIN_NOTE_LENGTH }));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api(`/api/wiki/branches/${selectedBranch.id}/close`, { method: "POST" });
      advanceAfterAction();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("The action failed"));
    } finally {
      setBusy(false);
    }
  }, [selectedBranch, actionMode, note, advanceAfterAction, t]);

  const handleWithdraw = React.useCallback(async () => {
    if (!selectedBranch) return;
    if (!window.confirm(t("Withdraw this contribution branch?"))) return;
    setBusy(true);
    setError(null);
    try {
      await api(`/api/wiki/branches/${selectedBranch.id}/close`, { method: "POST" });
      advanceAfterAction();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to withdraw the branch"));
    } finally {
      setBusy(false);
    }
  }, [selectedBranch, advanceAfterAction, t]);

  // ---------- Keyboard shortcuts ----------

  React.useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      // Ignore when typing in a form field.
      const target = e.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName;
        if (tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT" || target.isContentEditable) {
          if (e.key === "Escape") resetForm();
          return;
        }
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;

      switch (e.key) {
        case "j":
        case "ArrowDown":
          e.preventDefault();
          goNext();
          break;
        case "k":
        case "ArrowUp":
          e.preventDefault();
          goPrev();
          break;
        case "a":
          if (canReview && draft?.status === "pending" && !actionMode) {
            e.preventDefault();
            void handleApprove();
          }
          break;
        case "r":
          if (canReview && draft?.status === "pending") {
            e.preventDefault();
            setActionMode("reject");
            setNote("");
            setTimeout(() => noteRef.current?.focus(), 0);
          }
          break;
        case "c":
          if (canReview && draft?.status === "pending") {
            e.preventDefault();
            setActionMode("request_changes");
            setNote("");
            setTimeout(() => noteRef.current?.focus(), 0);
          }
          break;
        case "Escape":
          if (actionMode) {
            e.preventDefault();
            resetForm();
          }
          break;
        case "?":
          e.preventDefault();
          setHelpOpen((o) => !o);
          break;
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [draft, canReview, actionMode, goNext, goPrev, handleApprove, resetForm]);

  // ---------- Render ----------

  const currentUserId = user?.id ?? null;
  const isOwnDraft = !!draft && !!currentUserId && draft.author_id === currentUserId;
  const isCreate = draft?.draft_kind === "create";
  const isPending = draft?.status === "pending";
  const isNeedsRevision = draft?.status === "needs_revision";

  return (
    <div className="flex-1 min-h-0 -mx-6 -my-4 md:-mx-8 lg:-mx-10 grid grid-cols-[320px_1fr_340px] gap-0 border-t border-border">
      {/* ============================ Left pane: queue ========================= */}
      <aside className="border-r border-border flex flex-col min-h-0 bg-card/30">
        <div className="p-3 border-b border-border space-y-2">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold">{t("Review queue")}</h2>
            <button
              type="button"
              onClick={() => setHelpOpen((o) => !o)}
              className="text-[11px] text-muted-foreground hover:text-foreground px-1.5 py-0.5 rounded hover:bg-muted"
              title={t("Keyboard shortcuts")}
            >
              <kbd className="font-mono">?</kbd>
            </button>
          </div>

          <div className="inline-flex rounded-md border border-border bg-background p-0.5 w-full">
            {([
              { v: "review" as const, l: t("To review"), i: "fact_check" },
              { v: "mine" as const, l: t("Mine"), i: "edit_note" },
            ]).map((opt) => (
              <button
                key={opt.v}
                type="button"
                onClick={() => updateUrl({ mine: opt.v === "mine" ? "true" : null, draft: null })}
                className={`flex-1 flex items-center justify-center gap-1 px-2 py-1 rounded text-xs font-medium transition-colors ${
                  scopeMode === opt.v
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:text-foreground hover:bg-muted"
                }`}
              >
                <span className="material-symbols-outlined" style={{ fontSize: 14 }}>{opt.i}</span>
                {opt.l}
              </button>
            ))}
          </div>

          <select
            value={status}
            onChange={(e) => updateUrl({ status: e.target.value, draft: null })}
            className="w-full h-8 rounded-md border border-input bg-background px-2 text-xs outline-none focus-visible:border-ring"
          >
            {STATUS_OPTIONS.map((o) => (
              <option key={o} value={o}>{label("draftStatus", o)}</option>
            ))}
          </select>

          {scopeOptions.length > 1 && (
            <select
              value={scopeKey}
              onChange={(e) => updateUrl({ scope: e.target.value || null, draft: null })}
              className="w-full h-8 rounded-md border border-input bg-background px-2 text-xs outline-none focus-visible:border-ring"
              title={t("Filter by scope")}
            >
              <option value="">{t("All scopes ({n})", { n: drafts.length })}</option>
              {scopeOptions.map((o) => (
                <option key={o.key} value={o.key}>{o.label}</option>
              ))}
            </select>
          )}

          <div className="flex items-center justify-between text-[11px] text-muted-foreground">
            <span>
              {loading
                ? t("Loading…")
                : scopeKey
                  ? drafts.length === 1
                    ? t("{shown} of {n} draft", { shown: filteredDrafts.length, n: drafts.length })
                    : t("{shown} of {n} drafts", { shown: filteredDrafts.length, n: drafts.length })
                  : drafts.length === 1
                    ? t("{n} draft", { n: drafts.length })
                    : t("{n} drafts", { n: drafts.length })}
            </span>
            <button
              type="button"
              onClick={load}
              className="hover:text-foreground gap-0.5 inline-flex items-center"
              title={t("Refresh")}
            >
              <span className="material-symbols-outlined" style={{ fontSize: 14 }}>refresh</span>
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto min-h-0">
          {loading ? null : filteredDrafts.length === 0 ? (
            <div className="p-4">
              <EmptyState
                icon="inbox"
                title={t("Empty queue")}
                description={
                  scopeKey && drafts.length > 0
                    ? t("No drafts in this scope. Switch to 'All scopes' to see others.")
                    : t("No drafts with the status \"{status}\".", { status: label("draftStatus", status) })
                }
              />
            </div>
          ) : (
            <ul className="divide-y divide-border">
              {filteredDrafts.map((d) => {
                const active = selectedId === d.id;
                return (
                  <li key={d.id}>
                    <button
                      type="button"
                      onClick={() => updateUrl({ draft: d.id })}
                      className={`w-full text-left px-3 py-2.5 hover:bg-muted/50 transition-colors ${
                        active ? "bg-primary/10 border-l-2 border-l-primary" : "border-l-2 border-l-transparent"
                      }`}
                    >
                      <div className="flex items-center gap-1.5 mb-0.5">
                        {d.has_conflict && (
                          <span className="text-[9px] uppercase tracking-wide px-1 py-px rounded bg-destructive/15 text-destructive">
                            {t("conflict")}
                          </span>
                        )}
                        <p className="text-sm font-medium truncate flex-1">
                          {d.name}
                        </p>
                      </div>
                      <p className="text-[11px] text-muted-foreground font-mono truncate">
                        {label("scope", d.scope_type)} · {d.draft_count === 1
                          ? t("{n} file changed", { n: d.draft_count })
                          : t("{n} files changed", { n: d.draft_count })}
                      </p>
                      <div className="flex items-center gap-2 mt-1 text-[11px] text-muted-foreground">
                        <span>{d.author_name || "?"}</span>
                        <span>·</span>
                        <span>{relativeTime(d.created_at)}</span>
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </aside>

      {/* ============================ Center pane: diff ======================== */}
      <section className="flex flex-col min-h-0 bg-background">
        {!draft ? (
          <div className="flex-1 flex items-center justify-center p-8">
            <p className="text-sm text-muted-foreground italic">
              {loading ? t("Loading…") : t("Select a draft from the queue.")}
            </p>
          </div>
        ) : (
          <>
            {/* Sticky header with title + tab toggle */}
            <div className="border-b border-border px-5 py-3 sticky top-0 bg-background z-10">
              <div className="flex items-start justify-between gap-4">
                <div className="min-w-0">
                  <h1 className="text-base font-semibold flex items-center gap-2 flex-wrap">
                    <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-900/40 text-amber-700 dark:text-amber-200">
                      {t("Contribution branch")}
                    </span>
                    <span className="truncate">{selectedBranch?.name}</span>
                  </h1>
                  <p className="text-xs text-muted-foreground mt-0.5">
                    {selectedBranch?.description || t("This branch has no description.")}
                  </p>
                </div>
                <div className="text-[11px] text-muted-foreground tabular-nums shrink-0">
                  {activeIdx + 1} / {filteredDrafts.length}
                </div>
              </div>

              {selectedBranch?.has_conflict && (
                <div className="mt-3 p-3 rounded-xl border border-rose-200 bg-rose-50 text-xs text-rose-700 flex items-center gap-2">
                  <span className="material-symbols-outlined text-sm">warning</span>
                  <span><strong>{t("Conflict found:")}</strong> {t("Changes in this branch conflict with the main wiki. The author must rebase the branch before it can be merged.")}</span>
                </div>
              )}

              {/* Files changed tabs selector */}
              {branchDrafts.length > 0 && (
                <div className="mt-4 flex flex-wrap gap-2 items-center">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">{t("Changed files ({n}):", { n: branchDrafts.length })}</span>
                  {branchDrafts.map((d, idx) => (
                    <button
                      key={d.id}
                      onClick={() => setActiveDraftIdx(idx)}
                      className={`px-2.5 py-1 rounded text-xs transition-all cursor-pointer font-medium border flex items-center gap-1.5 ${
                        activeDraftIdx === idx
                          ? "bg-primary/10 border-primary text-primary"
                          : "border-border bg-background hover:bg-muted text-muted-foreground hover:text-foreground"
                      }`}
                    >
                      <span className="material-symbols-outlined text-[12px]">
                        {d.draft_kind === "create" ? "add_box" : "edit"}
                      </span>
                      {d.page_title || d.page_slug}
                      {d.has_conflict && <span className="w-1.5 h-1.5 rounded-full bg-destructive animate-pulse" />}
                    </button>
                  ))}
                </div>
              )}

              {/* Tab toggle */}
              <div className="flex gap-1 mt-3">
                {(isCreate ? (["proposed"] as const) : (["diff", "proposed", "current"] as const)).map((tab) => (
                  <button
                    key={tab}
                    type="button"
                    onClick={() => setCenterTab(tab)}
                    className={`px-2.5 py-1 rounded-md text-xs font-medium transition-colors ${
                      centerTab === tab
                        ? "bg-primary text-primary-foreground"
                        : "text-muted-foreground hover:text-foreground hover:bg-muted"
                    }`}
                  >
                    {t(CENTER_TAB_LABELS[tab])}
                  </button>
                ))}

                {centerTab === "diff" && !isCreate && drafts.length > 1 && (
                  <div className="ml-auto flex items-center gap-1.5 text-[11px] text-muted-foreground">
                    <span>{t("Compare with:")}</span>
                    <select
                      value={compareWithDraftId}
                      onChange={(e) => setCompareWithDraftId(e.target.value)}
                      className="h-6 rounded border border-input bg-background px-1.5 text-[11px] focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <option value="">{t("Current page")}</option>
                      {drafts
                        .filter((d) => d.id !== draft.id && d.draft_kind !== "create" && d.page_id === draft.page_id)
                        .map((d) => (
                          <option key={d.id} value={d.id}>
                            {(d.revision_round ?? 0) > 0
                              ? t("Draft by {name} (r{n})", { name: d.author_name || "?", n: d.revision_round + 1 })
                              : t("Draft by {name}", { name: d.author_name || "?" })}
                          </option>
                        ))}
                    </select>
                  </div>
                )}
              </div>
            </div>

            {/* Scrollable content */}
            <div className="flex-1 overflow-y-auto min-h-0 px-5 py-4">
              {centerTab === "diff" && !isCreate ? (
                pageContentLoading ? (
                  <p className="text-xs text-muted-foreground italic">{t("Loading current page…")}</p>
                ) : (
                  <WikiDraftDiff
                    oldText={
                      compareWithDraftId
                        ? drafts.find((d) => d.id === compareWithDraftId)?.content_md ?? pageContent
                        : pageContent
                    }
                    newText={draft.content_md}
                    mode="unified"
                    contextLines={3}
                  />
                )
              ) : centerTab === "proposed" || isCreate ? (
                draft.content_md.trim() ? (
                  <WikiContent markdown={draft.content_md} />
                ) : (
                  <p className="text-sm text-muted-foreground italic">{t("Empty content.")}</p>
                )
              ) : (
                <WikiContent markdown={pageContent || `_${t("(empty page)")}_`} />
              )}
            </div>
          </>
        )}
      </section>

      {/* ============================ Right pane: meta + actions =============== */}
      <aside className="border-l border-border flex flex-col min-h-0 bg-card/30">
        {!draft ? (
          <div className="p-4 text-xs text-muted-foreground italic">{t("No draft selected.")}</div>
        ) : (
          <div className="flex-1 overflow-y-auto min-h-0 p-4 space-y-4">
            {/* Author block */}
            <section>
              <p className="text-[11px] uppercase tracking-wide text-muted-foreground mb-1">{t("Author")}</p>
              <p className="text-sm font-medium">{draft.author_name || t("Unknown")}</p>
              {draft.author_stats && draft.author_stats.total_reviewed > 0 ? (
                <p className="text-[11px] text-muted-foreground tabular-nums" title={
                  draft.author_stats.needs_revision
                    ? t("{approved} approved · {rejected} rejected · {returned} returned", {
                        approved: draft.author_stats.approved,
                        rejected: draft.author_stats.rejected,
                        returned: draft.author_stats.needs_revision,
                      })
                    : t("{approved} approved · {rejected} rejected", {
                        approved: draft.author_stats.approved,
                        rejected: draft.author_stats.rejected,
                      })
                }>
                  {t("{approved}✓ · {percent}% accuracy", {
                    approved: draft.author_stats.approved,
                    percent: Math.round(draft.author_stats.accuracy * 100),
                  })}
                </p>
              ) : (
                <p className="text-[11px] text-muted-foreground italic">{t("first contribution")}</p>
              )}
            </section>

            {/* Submission */}
            <section>
              <p className="text-[11px] uppercase tracking-wide text-muted-foreground mb-1">{t("Submitted")}</p>
              <p className="text-sm">{relativeTime(draft.created_at)}</p>
              <p className="text-[11px] text-muted-foreground">{t("round {n}", { n: (draft.revision_round ?? 0) + 1 })}</p>
              {draft.note && (
                <p className="text-xs text-muted-foreground mt-1.5 italic">&ldquo;{draft.note}&rdquo;</p>
              )}
              {isNeedsRevision && draft.last_returned_note && (
                <p className="text-xs text-muted-foreground mt-1.5">
                  <span className="font-medium">{t("Reviewer asked:")}</span> {draft.last_returned_note}
                </p>
              )}
            </section>

            {/* Suggested metadata for create drafts */}
            {isCreate && draft.suggested_metadata && (
              <section>
                <p className="text-[11px] uppercase tracking-wide text-muted-foreground mb-1">{t("Suggested page")}</p>
                <p className="text-xs">
                  <span className="font-mono">{draft.suggested_metadata.slug}</span>
                </p>
                <p className="text-[11px] text-muted-foreground">
                  {label("wikiPageType", draft.suggested_metadata.page_type)} · {label("scope", draft.suggested_metadata.scope_type)}
                </p>
                {!!draft.suggested_metadata.knowledge_type_slugs?.length && (
                  <p className="text-[11px] text-muted-foreground mt-1">
                    {t("Tags: {tags}", { tags: draft.suggested_metadata.knowledge_type_slugs.join(", ") })}
                  </p>
                )}
              </section>
            )}

            {/* Suggested reviewers */}
            {draft.suggested_reviewers && draft.suggested_reviewers.length > 0 && (
              <section>
                <p className="text-[11px] uppercase tracking-wide text-muted-foreground mb-1">{t("Suggested reviewers")}</p>
                <ul className="space-y-0.5">
                  {draft.suggested_reviewers.map((r) => (
                    <li key={r.id} className="text-xs flex justify-between items-baseline gap-2">
                      <span className="truncate">{r.name || r.email || "?"}</span>
                      <span className="text-[10px] text-muted-foreground tabular-nums shrink-0">{r.score}</span>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {/* AI check panel */}
            <section>
              <p className="text-[11px] uppercase tracking-wide text-muted-foreground mb-1">{t("AI pre-review")}</p>
              <WikiAiCheckPanel status={draft.ai_check_status} results={draft.ai_check_results} />
            </section>

            {/* Action area */}
            <section className="border-t border-border pt-3">
              {error && <p className="text-xs text-destructive mb-2">{error}</p>}

              {actionMode === "reject" || actionMode === "request_changes" ? (
                <div className="space-y-2">
                  <label className="block text-xs font-medium">
                    {actionMode === "reject" ? t("Rejection reason") : t("What needs to change?")}
                  </label>
                  <textarea
                    ref={noteRef}
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    rows={4}
                    placeholder={
                      actionMode === "reject"
                        ? t("Tell the author why this was rejected…")
                        : t("Explain what to fix before resubmission…")
                    }
                    className="w-full rounded-md border border-input bg-background px-2.5 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-ring resize-none"
                  />
                  <p className="text-[10px] text-muted-foreground">
                    {t("{n}/{min} characters minimum", { n: note.trim().length, min: MIN_NOTE_LENGTH })}
                  </p>
                  <div className="flex gap-2 justify-end">
                    <Button variant="outline" size="sm" onClick={resetForm} disabled={busy}>
                      {t("Cancel")} <kbd className="ml-1 text-[10px] opacity-60">Esc</kbd>
                    </Button>
                    <Button
                      size="sm"
                      variant={actionMode === "reject" ? "destructive" : "default"}
                      onClick={handleNoteSubmit}
                      disabled={busy || note.trim().length < MIN_NOTE_LENGTH}
                    >
                      {busy ? (
                        <span className="material-symbols-outlined text-sm animate-spin">progress_activity</span>
                      ) : (
                        <span className="material-symbols-outlined text-sm">
                          {actionMode === "reject" ? "cancel" : "edit_note"}
                        </span>
                      )}
                      {actionMode === "reject" ? t("Confirm reject") : t("Send back")}
                    </Button>
                  </div>
                </div>
              ) : isOwnDraft ? (
                <div className="space-y-2">
                  <p className="text-xs text-muted-foreground italic">{t("This is your draft.")}</p>
                  {(isPending || isNeedsRevision) && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={handleWithdraw}
                      disabled={busy}
                      className="w-full"
                    >
                      <span className="material-symbols-outlined text-sm mr-1">remove_circle</span>
                      {t("Withdraw")}
                    </Button>
                  )}
                </div>
              ) : !isPending ? (
                <p className="text-xs text-muted-foreground italic">
                  {draft.status === "needs_revision"
                    ? t("Waiting for the author to resubmit.")
                    : t("Draft status: {status}", { status: label("draftStatus", draft.status) })}
                </p>
              ) : !canReview ? null : (
                <div className="space-y-2">
                  <Button
                    size="sm"
                    onClick={handleApprove}
                    disabled={busy || selectedBranch?.has_conflict}
                    className="w-full justify-between"
                  >
                    <span className="inline-flex items-center gap-1.5">
                      <span className="material-symbols-outlined text-sm">check_circle</span>
                      {t("Approve & Merge")}
                    </span>
                    <kbd className="text-[10px] opacity-70">A</kbd>
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => { setActionMode("request_changes"); setNote(""); setTimeout(() => noteRef.current?.focus(), 0); }}
                    disabled={busy}
                    className="w-full justify-between"
                  >
                    <span className="inline-flex items-center gap-1.5">
                      <span className="material-symbols-outlined text-sm">edit_note</span>
                      {t("Request changes")}
                    </span>
                    <kbd className="text-[10px] opacity-70">C</kbd>
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => { setActionMode("reject"); setNote(""); setTimeout(() => noteRef.current?.focus(), 0); }}
                    disabled={busy}
                    className="w-full justify-between"
                  >
                    <span className="inline-flex items-center gap-1.5">
                      <span className="material-symbols-outlined text-sm">cancel</span>
                      {t("Reject")}
                    </span>
                    <kbd className="text-[10px] opacity-70">R</kbd>
                  </Button>
                </div>
              )}
            </section>
          </div>
        )}
      </aside>

      {/* Keyboard help overlay */}
      {helpOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          onClick={() => setHelpOpen(false)}
        >
          <div
            className="bg-background border border-border rounded-xl shadow-lg p-6 max-w-md w-full"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-sm font-semibold">{t("Keyboard shortcuts")}</h3>
              <button
                type="button"
                onClick={() => setHelpOpen(false)}
                className="text-muted-foreground hover:text-foreground"
              >
                <span className="material-symbols-outlined text-base">close</span>
              </button>
            </div>
            <dl className="space-y-2 text-sm">
              {SHORTCUTS.map(([key, action]) => (
                <div key={key} className="flex justify-between items-baseline">
                  <kbd className="text-xs font-mono bg-muted px-1.5 py-0.5 rounded">{key}</kbd>
                  <span className="text-xs text-muted-foreground">{t(action)}</span>
                </div>
              ))}
            </dl>
            <p className="text-[10px] text-muted-foreground mt-4 italic">
              {t("Shortcuts disabled while focus is in a text field.")}
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
