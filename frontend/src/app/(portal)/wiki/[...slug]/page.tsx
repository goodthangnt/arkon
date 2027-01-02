"use client";

import React from "react";
import { useParams, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { refreshWikiPages } from "@/lib/use-wiki-pages";
import { useAuth } from "@/lib/auth";
import { canCreateIn } from "@/lib/access";
import { webAddress } from "@/lib/web-address";
import { scopeQuery, useWikiScopes } from "@/lib/hooks/use-wiki-scopes";
import { useI18n } from "@/lib/i18n/provider";
import { WikiPageDetail, DraftResponse } from "@/types/wiki";
import { WikiPageTree } from "@/components/wiki/wiki-page-tree";
import { WikiContent } from "@/components/wiki/wiki-content";
import { WikiSidebarRight } from "@/components/wiki/wiki-backlinks";
import { WikiEditor } from "@/components/wiki/wiki-editor";
import { WikiDraftBanner } from "@/components/wiki/wiki-draft-banner";
import { wikiTypeGroupLabel } from "@/components/wiki/wiki-type-badge";
import { WikiSearchDialog } from "@/components/wiki/wiki-search-dialog";
import { WikiScopeSwitcher } from "@/components/wiki/wiki-scope-switcher";
import { WikiCreatePageDialog } from "@/components/wiki/wiki-create-page-dialog";
import { WikiStatusBadge, WikiStatus } from "@/components/wiki/wiki-status-badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { WikiScope } from "@/types/wiki";
import { EmptyState } from "@/components/shared/empty-state";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import Link from "next/link";

export default function WikiPageViewer() {
  const params = useParams();
  const searchParams = useSearchParams();
  const { user, isAdmin, canManage } = useAuth();
  const { t, label, formatNumber } = useI18n();
  const megabytes = (bytes?: number | null) =>
    formatNumber((bytes || 0) / 1024 / 1024, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const slugParts = Array.isArray(params.slug) ? params.slug : [params.slug ?? ""];
  const fullSlug = slugParts.join("/");
  const isSourceView = slugParts[0] === "source" && slugParts.length === 2;
  const sourceId = isSourceView ? slugParts[1] : null;
  const scopeType = searchParams.get("scopeType") || undefined;
  const scopeId = searchParams.get("scopeId") || undefined;
  const [page, setPage] = React.useState<WikiPageDetail | null>(null);
  const [sourceData, setSourceData] = React.useState<any | null>(null);
  const [citations, setCitations] = React.useState<any[]>([]);
  const [notFound, setNotFound] = React.useState(false);
  const [loading, setLoading] = React.useState(true);
  const [searchOpen, setSearchOpen] = React.useState(false);
  const [createOpen, setCreateOpen] = React.useState(false);
  const [dialogScope, setDialogScope] = React.useState<WikiScope | null>(null);
  // Author-side: the draft the user is currently resubmitting (needs_revision).
  // When set, the page replaces the read view with a WikiEditor pre-filled
  // with the draft's previous content.
  const [editingDraft, setEditingDraft] = React.useState<DraftResponse | null>(null);

  // Edit mode
  const [mode, setMode] = React.useState<"view" | "edit">("view");

  // Pending drafts (for editors/admins)
  const [drafts, setDrafts] = React.useState<DraftResponse[]>([]);

  const loadedScopes = useWikiScopes();
  const scopes = loadedScopes ?? [];
  const canEdit = !!page?.can_edit;

  // The scope of the page itself. The address may lack it, for example in a link
  // from a notification. A document view has none and falls back to the first scope.
  const shownScope = page?.scope_type ? page : { scope_type: scopeType, scope_id: scopeId };
  const currentScope: WikiScope = scopes.find(
    (s) => s.scope_type === shownScope.scope_type && s.scope_id === (shownScope.scope_id ?? null),
  ) ?? (shownScope.scope_id
    ? { scope_type: shownScope.scope_type ?? "department", scope_id: shownScope.scope_id, name: page?.scope_name ?? label("scope", shownScope.scope_type ?? "department") }
    : (!isAdmin && scopes[0]) || { scope_type: "global", scope_id: null, name: label("scope", "global") });

  // "Back" and links inside the page keep the scope
  const backHref = currentScope.scope_id ? `/wiki?${scopeQuery(currentScope)}` : "/wiki";
  const scopeLinkSuffix = currentScope.scope_id
    ? `?scopeType=${currentScope.scope_type}&scopeId=${currentScope.scope_id}` : "";

  // ---------------------------------------------------------------------------
  // Load page
  // ---------------------------------------------------------------------------
  React.useEffect(() => {
    if (!fullSlug) return;
    setLoading(true);
    setNotFound(false);
    setPage(null);
    setSourceData(null);
    setMode("view");

    if (isSourceView && sourceId) {
      api<any>(`/api/sources/${sourceId}`)
        .then((data) => {
          setSourceData(data);
          // Provision a dummy page to satisfy the breadcrumbs and right sidebar metadata layout
          setPage({
            slug: fullSlug,
            title: data.title || data.file_name || "",
            page_type: "source",
            status: "evergreen",
            summary: "",
            knowledge_type_slugs: [],
            source_ids: [sourceId],
            version: 1,
            can_edit: false,
            updated_at: data.updated_at || new Date().toISOString(),
            content_md: "",
            backlinks: [],
            outlinks: [],
          });
        })
        .catch((err) => {
          if (err?.status === 404 || err?.message?.includes("404")) {
            setNotFound(true);
          }
        })
        .finally(() => setLoading(false));
    } else {
      const scopeParams = scopeId ? `?${scopeQuery({ scope_type: scopeType, scope_id: scopeId })}` : "";
      api<WikiPageDetail>(`/api/wiki/pages/${encodeURIComponent(fullSlug)}${scopeParams}`)
        .then((data) => setPage(data))
        .catch((err) => {
          if (err?.status === 404 || err?.message?.includes("404")) {
            setNotFound(true);
          }
        })
        .finally(() => setLoading(false));
    }
  }, [fullSlug, scopeType, scopeId, isSourceView, sourceId]);

  // Load parallel citations (sources metadata) for page references
  React.useEffect(() => {
    if (page && !isSourceView && page.source_ids && page.source_ids.length > 0) {
      Promise.all(
        page.source_ids.map((id) =>
          api<any>(`/api/sources/${id}`).catch(() => null)
        )
      ).then((res) => {
        setCitations(res.filter(Boolean));
      });
    } else {
      setCitations([]);
    }
  }, [page, isSourceView]);

  // Dynamically inject standard Markdown footnote definitions at rendering time
  const contentWithFootnotes = React.useMemo(() => {
    if (!page || isSourceView || !citations.length) return page?.content_md || "";
    let append = "\n\n---\n\n";
    citations.forEach((c, idx) => {
      append += `[^${idx + 1}]: [${c.title || c.file_name}](/wiki/source/${c.id})\n`;
    });
    return page.content_md + append;
  }, [page, citations, isSourceView]);

  // ---------------------------------------------------------------------------
  // Load pending drafts (editors/admins only, after page loaded)
  // ---------------------------------------------------------------------------
  const fetchDrafts = React.useCallback(() => {
    // Only people who may change the page can do something with its drafts
    if (!page?.can_edit) {
      setDrafts([]);
      return;
    }
    api<DraftResponse[]>(
      `/api/wiki/pages/${encodeURIComponent(fullSlug)}/drafts?${scopeQuery(page)}`
    )
      .then((data) =>
        setDrafts(
          data.filter((d) => d.status === "pending" || d.status === "needs_revision"),
        ),
      )
      .catch(() => setDrafts([]));
  }, [page, fullSlug]);

  React.useEffect(() => {
    fetchDrafts();
  }, [fetchDrafts]);

  // ---------------------------------------------------------------------------
  // Keyboard shortcut: ⌘K search
  // ---------------------------------------------------------------------------
  React.useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "k") {
        e.preventDefault();
        setSearchOpen(true);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  // ---------------------------------------------------------------------------
  // Save handlers
  // ---------------------------------------------------------------------------
  const handleSaveEdit = async (content: string, note: string) => {
    // Direct edit endpoint reads scope from query params (it accepts them via
    // FastAPI Query). Pass both via the URL so the backend resolves the page
    // in the correct scope even when the same slug exists elsewhere.
    if (!page) return;
    const updated = await api<WikiPageDetail>(
      `/api/wiki/pages/${encodeURIComponent(fullSlug)}?${scopeQuery(page)}`,
      {
        method: "PUT",
        body: { content_md: content, change_note: note || undefined },
      }
    );
    setPage(updated);
    setMode("view");
    refreshWikiPages();
  };

  const handleDraftApproved = (draftId: string) => {
    setDrafts((prev) => prev.filter((d) => d.id !== draftId));
    // Reload page content — the approved draft has been applied
    if (!page) return;
    api<WikiPageDetail>(`/api/wiki/pages/${encodeURIComponent(fullSlug)}?${scopeQuery(page)}`)
      .then(setPage)
      .catch(() => {});
  };

  const handleDraftRejected = (draftId: string) => {
    setDrafts((prev) => prev.filter((d) => d.id !== draftId));
  };

  const handleDraftWithdrawn = (draftId: string) => {
    setDrafts((prev) => prev.filter((d) => d.id !== draftId));
  };

  const handleResubmitOpen = (draft: DraftResponse) => {
    setEditingDraft(draft);
  };

  const handleResubmitSave = async (content: string, note: string) => {
    if (!editingDraft) return;
    await api(`/api/wiki/drafts/${editingDraft.id}/content`, {
      method: "PATCH",
      body: { content_md: content, note: note || undefined },
    });
    setEditingDraft(null);
    // Refresh draft list so the banner shows the new pending status.
    fetchDrafts();
  };

  // ---------------------------------------------------------------------------
  // Render
  // ---------------------------------------------------------------------------
  return (
    <>
      <PageHeader
        title={t("Knowledge Wiki")}
        description={t("Compiled knowledge from your organization's documents.")}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <WikiScopeSwitcher current={currentScope} scopes={scopes} />
            <Button
              variant="outline"
              onClick={() => setSearchOpen(true)}
              className="gap-2"
            >
              <span className="material-symbols-outlined text-base">search</span>
              {t("Search")}
              <kbd className="hidden sm:inline-block ml-1 px-1.5 py-0.5 rounded border border-border text-xs font-mono text-muted-foreground">
                ⌘K
              </kbd>
            </Button>
            {user && canCreateIn(user, currentScope) && (
              <Button
                variant="outline"
                onClick={() => {
                  setDialogScope(null);
                  setCreateOpen(true);
                }}
                className="gap-2"
                title={t("Create a new page in {scope}", { scope: currentScope.name })}
              >
                <span className="material-symbols-outlined text-base">add</span>
                {t("New page")}
              </Button>
            )}
            {canManage && (
              <Link
                href="/wiki/review"
                className="inline-flex h-8 items-center gap-1.5 px-2.5 rounded-lg text-sm font-medium border border-border bg-background hover:bg-muted transition-colors"
                title={t("Drafts you authored and drafts waiting for your review")}
              >
                <span className="material-symbols-outlined" style={{ fontSize: 16 }}>edit_note</span>
                {t("Contributions")}
              </Link>
            )}
            <Link
              href="/wiki/graph"
              className="inline-flex h-8 items-center gap-1.5 px-2.5 rounded-lg text-sm font-medium bg-primary text-primary-foreground hover:bg-primary/90 transition-colors"
            >
              <span className="material-symbols-outlined" style={{ fontSize: 16 }}>hub</span>
              {t("Graph View")}
            </Link>
          </div>
        }
      />

      <div className="flex-1 flex gap-0 -mx-6 md:-mx-8 lg:-mx-10 -mb-6 md:-mb-8 lg:-mb-10 min-h-0 border-t border-border overflow-hidden">
        {/* Left: Page Tree — same scope-grouped layout as /wiki. We do NOT
            filter the pages by scope, so the sidebar is identical across all
            wiki pages; the active page's scope bucket auto-expands. */}
        <WikiPageTree
          activeSlug={fullSlug}
          groupByScope
          activeScope={currentScope}
          canCreateIn={(scope) => !!user && canCreateIn(user, scope)}
          onCreatePage={(scope) => {
            setDialogScope(scopes.find((s) => s.scope_type === scope.scope_type && s.scope_id === scope.scope_id) ?? null);
            setCreateOpen(true);
          }}
        />

        {/* Center: Content */}
        <div className="flex-1 overflow-y-auto min-w-0">
          {loading ? (
            <div className="px-4 py-8">
              <div className="flex items-center gap-2 mb-4">
                <div className="h-4 w-16 rounded bg-muted animate-pulse" />
                <div className="h-4 w-4 text-muted-foreground">/</div>
                <div className="h-4 w-24 rounded bg-muted animate-pulse" />
              </div>
              <div className="h-10 w-2/3 rounded-lg bg-muted animate-pulse mb-3" />
              <div className="h-4 w-full rounded bg-muted animate-pulse mb-2" />
              <div className="h-4 w-5/6 rounded bg-muted animate-pulse mb-8" />
              <div className="space-y-3">
                {Array.from({ length: 8 }).map((_, i) => (
                  <div
                    key={i}
                    className="h-4 rounded bg-muted animate-pulse"
                    style={{ width: `${85 - i * 5}%`, opacity: 1 - i * 0.08 }}
                  />
                ))}
              </div>
            </div>
          ) : notFound ? (
            <div className="px-8 py-12">
              <EmptyState
                icon="find_in_page"
                title={t("Page not found")}
                description={t("No wiki page found for \"{slug}\". It may not have been compiled yet.", { slug: fullSlug })}
              />
            </div>
          ) : page ? (
            <div className="px-4 py-8">
              {/* Breadcrumb & Back Button */}
              <div className="flex items-center gap-3 mb-6">
                <Link
                  href={backHref}
                  className="flex items-center justify-center w-8 h-8 rounded-full border border-border bg-background text-muted-foreground hover:bg-accent hover:text-foreground transition-colors shrink-0 shadow-sm"
                  title={t("Back to Wiki")}
                >
                  <span className="material-symbols-outlined text-[18px]">arrow_back</span>
                </Link>

                <nav className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  <Link
                    href={backHref}
                    className="hover:text-foreground transition-colors font-medium"
                  >
                    {t("Wiki")}
                  </Link>
                  <span className="material-symbols-outlined text-muted-foreground/50" style={{ fontSize: 14 }}>chevron_right</span>
                  <span className="font-medium">
                    {t(wikiTypeGroupLabel(page.page_type))}
                  </span>
                  <span className="material-symbols-outlined text-muted-foreground/50" style={{ fontSize: 14 }}>chevron_right</span>
                  <span className="text-foreground font-semibold truncate max-w-[200px]">
                    {page.title || t("Document")}
                  </span>
                </nav>
              </div>

              {/* Page header + Edit button */}
              <div className="flex items-start justify-between gap-4 mb-8">
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-3 flex-wrap">
                    <h1 className="font-heading text-4xl font-normal leading-tight text-foreground">
                      {page.title || t("Document")}
                    </h1>
                    {page.page_type !== "index" && page.page_type !== "log" && page.page_type !== "hot" && page.page_type !== "source" && (
                      (canEdit) ? (
                        <DropdownMenu>
                          <DropdownMenuTrigger className="cursor-pointer">
                              <WikiStatusBadge status={page.status} className="mt-1 shrink-0" />
                          </DropdownMenuTrigger>
                          <DropdownMenuContent align="start">
                            {(["seed", "developing", "mature", "evergreen"] as WikiStatus[]).map((s) => (
                              <DropdownMenuItem
                                key={s}
                                onClick={async () => {
                                  try {
                                    await api(`/api/wiki/pages/${page.slug}/status?${scopeQuery(page)}`, {
                                      method: "PATCH",
                                      body: { status: s },
                                    });
                                    setPage((prev) => prev ? { ...prev, status: s } : prev);
                                    refreshWikiPages();
                                  } catch (err) {
                                    alert(err instanceof Error ? err.message : t("Action failed"));
                                  }
                                }}
                                disabled={page.status === s}
                                className="gap-2"
                              >
                                <WikiStatusBadge status={s} />
                              </DropdownMenuItem>
                            ))}
                          </DropdownMenuContent>
                        </DropdownMenu>
                      ) : (
                        <WikiStatusBadge status={page.status} className="mt-1 shrink-0" />
                      )
                    )}
                  </div>
                </div>

                {mode === "view" && !isSourceView && canEdit && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setMode("edit")}
                    className="shrink-0 gap-1.5 mt-1"
                  >
                    <span className="material-symbols-outlined text-sm">edit</span>
                    {t("Edit")}
                  </Button>
                )}
              </div>

              {/* Draft banner — visible to reviewers AND to authors of own drafts. */}
              {mode === "view" && !editingDraft && drafts.length > 0 && (
                <div className="mb-6">
                  <WikiDraftBanner
                    drafts={drafts}
                    currentContent={page.content_md}
                    currentUserId={user?.id ?? null}
                    onApproved={handleDraftApproved}
                    onRejected={handleDraftRejected}
                    onResubmitDraft={handleResubmitOpen}
                    onWithdrawn={handleDraftWithdrawn}
                  />
                </div>
              )}

              {/* Markdown body / direct-edit / resubmit-draft editor */}
              {editingDraft ? (
                <WikiEditor
                  initialContent={editingDraft.content_md}
                  noteLabel={t("Resubmission note")}
                  notePlaceholder={t("What changed in this round?")}
                  saveLabel={t("Resubmit draft")}
                  onSave={handleResubmitSave}
                  onCancel={() => setEditingDraft(null)}
                />
              ) : mode === "edit" ? (
                <WikiEditor
                  initialContent={page.content_md}
                  noteLabel={t("Change note")}
                  notePlaceholder={t("Briefly describe what you changed (optional)")}
                  saveLabel={t("Save Edit")}
                  onSave={handleSaveEdit}
                  onCancel={() => setMode("view")}
                />
              ) : isSourceView && sourceData ? (
                <div className="space-y-6">
                  {/* File information bar */}
                  <div className="flex flex-wrap items-center justify-between gap-4 p-4 rounded-xl border bg-card/50 shadow-sm">
                    <div className="flex items-center gap-3">
                      <span className="material-symbols-outlined text-4xl text-primary shrink-0">
                        {sourceData.source_type === "url" ? "language" : "description"}
                      </span>
                      <div className="min-w-0">
                        <h3 className="font-semibold text-foreground text-sm line-clamp-1 truncate max-w-[400px] flex items-center gap-2">
                          {sourceData.title || sourceData.file_name}
                          {sourceData.preserve_verbatim && (
                            <span
                              className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium bg-secondary text-secondary-foreground shrink-0"
                              title={t("Verbatim — searches the exact original document, skipping the wiki pipeline")}
                            >
                              {t("Verbatim")}
                            </span>
                          )}
                        </h3>
                        <p className="text-xs text-muted-foreground mt-0.5">
                          {sourceData.source_type === "url" ? (
                            <a href={webAddress(sourceData.url) ?? undefined} target="_blank" rel="noopener noreferrer" className="hover:underline flex items-center gap-1">
                              {sourceData.url}
                              <span className="material-symbols-outlined text-[10px]">open_in_new</span>
                            </a>
                          ) : (
                            t("Size: {size} MB", { size: megabytes(sourceData.file_size) })
                          )}
                          {sourceData.contributed_by_name && ` • ${t("Uploaded by: {name}", { name: sourceData.contributed_by_name })}`}
                        </p>
                      </div>
                    </div>

                    {sourceData.download_url && (
                      <Button
                        onClick={() => window.open(sourceData.download_url, "_blank")}
                        className="gap-2 shrink-0 shadow-sm hover:scale-[1.02] active:scale-[0.98] transition-all"
                      >
                        <span className="material-symbols-outlined text-sm">cloud_download</span>
                        {t("Download original")}
                      </Button>
                    )}
                  </div>

                  {/* Document Viewer Frame */}
                  <div className="border border-border rounded-2xl overflow-hidden shadow-sahara bg-card/30">
                    {sourceData.source_type === "file" && sourceData.download_url ? (
                      sourceData.file_name?.toLowerCase().endsWith(".pdf") ? (
                        <iframe
                          src={`${sourceData.download_url}#toolbar=1`}
                          className="w-full h-[700px] bg-background border-none"
                          title={sourceData.title || sourceData.file_name}
                        />
                      ) : sourceData.file_name?.toLowerCase().match(/\.(jpg|jpeg|png|gif|webp)$/) ? (
                        <div className="flex items-center justify-center p-8 bg-black/[0.02] min-h-[400px]">
                          <img
                            src={sourceData.download_url}
                            alt={sourceData.title || sourceData.file_name}
                            className="max-w-full max-h-[600px] object-contain rounded-lg border shadow-md"
                          />
                        </div>
                      ) : (
                        <div className="flex flex-col items-center justify-center p-12 text-center text-sm text-muted-foreground gap-3 min-h-[300px]">
                          <span className="material-symbols-outlined text-4xl text-muted-foreground/60">draft</span>
                          <div className="font-semibold text-foreground">{t("This format cannot be previewed here")}</div>
                          <p className="text-xs max-w-sm">{t("\"{name}\" is not a PDF or an image. Click \"Download original\" to read it.", { name: sourceData.file_name })}</p>
                        </div>
                      )
                    ) : sourceData.source_type === "url" ? (
                      <div className="flex flex-col items-center justify-center p-12 text-center text-sm text-muted-foreground gap-4 min-h-[350px]">
                        <span className="material-symbols-outlined text-5xl text-primary/60">language</span>
                        <div>
                          <div className="font-semibold text-foreground text-base">{t("Link to the original website")}</div>
                          <p className="text-xs max-w-md mt-1">{t("This is an external link. Open the website to read the full document.")}</p>
                        </div>
                        <Button
                          variant="outline"
                          disabled={!webAddress(sourceData.url)}
                          onClick={() => window.open(webAddress(sourceData.url) ?? undefined, "_blank", "noopener")}
                          className="gap-2"
                        >
                          <span className="material-symbols-outlined text-sm">open_in_new</span>
                          {t("Open original website")}
                        </Button>
                      </div>
                    ) : (
                      <div className="flex flex-col items-center justify-center p-12 text-center text-sm text-muted-foreground gap-2 min-h-[300px]">
                        <span className="material-symbols-outlined text-4xl">hourglass_empty</span>
                        <div>{t("The document has no attached file or is still being processed.")}</div>
                      </div>
                    )}
                  </div>
                </div>
              ) : (
                <div className="space-y-6">
                  <WikiContent markdown={contentWithFootnotes} linkSuffix={scopeLinkSuffix} />

                  {/* References card deck section at bottom of concept pages */}
                  {citations.length > 0 && (
                    <div className="mt-12 pt-8 border-t border-border">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-4 flex items-center gap-1.5">
                        <span className="material-symbols-outlined text-sm">description</span>
                        {t("References ({n})", { n: citations.length })}
                      </h3>
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        {citations.map((c, idx) => (
                          <div key={c.id} className="rounded-xl border bg-card p-4 flex flex-col justify-between shadow-sm hover:shadow-md transition-shadow">
                            <div>
                              <div className="flex items-center gap-1 text-[10px] text-muted-foreground/80 font-mono font-semibold mb-1 bg-black/[0.02] border rounded px-1.5 py-0.5 w-fit">
                                <span>{t("Citation [{n}]", { n: idx + 1 })}</span>
                              </div>
                              <h4 className="font-semibold text-sm line-clamp-2 text-foreground" title={c.title || c.file_name}>
                                {c.title || c.file_name}
                              </h4>
                              <p className="text-[10px] text-muted-foreground mt-1">
                                {c.source_type === "url" ? t("Web link") : t("File • {size} MB", { size: megabytes(c.file_size) })}
                              </p>
                            </div>
                            <div className="flex gap-2 mt-4 pt-3 border-t">
                              <Link
                                href={`/wiki/source/${c.id}${scopeLinkSuffix}`}
                                className="inline-flex items-center gap-1 text-xs text-primary font-medium hover:underline"
                              >
                                <span className="material-symbols-outlined text-xs">visibility</span>
                                {t("View document")} →
                              </Link>
                              {c.download_url && (
                                <a
                                  href={c.download_url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground font-medium hover:underline ml-auto"
                                >
                                  <span className="material-symbols-outlined text-xs">cloud_download</span>
                                  {t("Download")}
                                </a>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : null}
        </div>

        {/* Right: Sidebar (hidden on < lg, only in view mode) */}
        {page && mode === "view" && (
          <div className="hidden lg:block h-full">
            <WikiSidebarRight slug={fullSlug} page={page} linkSuffix={scopeLinkSuffix} />
          </div>
        )}
      </div>

      <WikiSearchDialog open={searchOpen} onOpenChange={setSearchOpen} />
      {canManage && (
        <WikiCreatePageDialog
          open={createOpen}
          onOpenChange={(o) => {
            setCreateOpen(o);
            if (!o) setDialogScope(null);
          }}
          defaultScope={dialogScope ?? currentScope}
          scopes={scopes}
        />
      )}
    </>
  );
}
