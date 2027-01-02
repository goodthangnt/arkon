"use client";

import React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { ensureWikiPages, useWikiPages } from "@/lib/use-wiki-pages";
import type { WikiScope } from "@/types/wiki";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import { WikiPageTree } from "@/components/wiki/wiki-page-tree";
import { WikiContent } from "@/components/wiki/wiki-content";
import { WikiTypeBadge, wikiTypeGroupLabel } from "@/components/wiki/wiki-type-badge";
import { ScopeBadge } from "@/components/shared/scope-badge";
import { WikiSearchDialog } from "@/components/wiki/wiki-search-dialog";
import { WikiScopeSwitcher } from "@/components/wiki/wiki-scope-switcher";
import { WikiCreatePageDialog } from "@/components/wiki/wiki-create-page-dialog";
import { EmptyState } from "@/components/shared/empty-state";
import { Pager } from "@/components/shared/pager";
import { useAuth } from "@/lib/auth";
import { canCreateIn } from "@/lib/access";
import { scopeQuery, useWikiScopes } from "@/lib/hooks/use-wiki-scopes";
import { hideRestrictedLinks } from "@/lib/wiki-links";
import { NoAccessYet } from "@/components/shared/restricted";
import { useI18n } from "@/lib/i18n/provider";

/** Cards on one page of the grid. */
const GRID_SIZE = 24;

const TYPE_TABS = ["all", "entity", "concept", "topic", "source"] as const;

export default function WikiIndexPage() {
  const searchParams = useSearchParams();
  const urlScopeType = searchParams.get("scope_type");
  const urlScopeId = searchParams.get("scope_id");

  const { t, label, formatDate } = useI18n();
  const { user, canManage } = useAuth();
  const scopes = useWikiScopes();

  const [indexMd, setIndexMd] = React.useState<string | null>(null);
  const wiki = useWikiPages();
  const [loading, setLoading] = React.useState(true);
  const [searchOpen, setSearchOpen] = React.useState(false);
  const [createOpen, setCreateOpen] = React.useState(false);
  const [prefillTitle, setPrefillTitle] = React.useState("");
  const [activeTab, setActiveTab] = React.useState<string>("all");
  const [gridPage, setGridPage] = React.useState(1);
  const grid = React.useRef<HTMLDivElement>(null);

  // `?new=1&title=<gap topic>` deep-link from the knowledge-gaps tab in
  // dashboard — auto-open the create dialog pre-filled with the
  // gap's normalized topic.
  React.useEffect(() => {
    if (searchParams.get("new") === "1") {
      setPrefillTitle(searchParams.get("title") || "");
      setCreateOpen(true);
    }
  }, [searchParams]);

  // The scope of the address, or else the first one the person can open: global for
  // admins, a department for others. Null while the scopes load or without any access.
  const selectedScope: WikiScope | null = React.useMemo(() => {
    if (!scopes) return null;
    return scopes.find((s) => s.scope_type === urlScopeType && (s.scope_id ?? null) === urlScopeId) ?? scopes[0] ?? null;
  }, [urlScopeType, urlScopeId, scopes]);

  // Refetch the index whenever the selected scope changes
  React.useEffect(() => {
    if (!selectedScope) return;
    let current = true;
    setLoading(true);
    setActiveTab("all");
    setGridPage(1);
    ensureWikiPages();
    api<{ content_md: string }>(`/api/wiki/index?${scopeQuery(selectedScope)}`)
      .then((idx) => { if (current) setIndexMd(idx.content_md || null); })
      .catch(() => { if (current) setIndexMd(null); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [selectedScope]);

  const allPages = React.useMemo(() => wiki.pages.filter((p) =>
    p.page_type !== "index" && p.page_type !== "log"
    && (p.scope_type || "global") === selectedScope?.scope_type
    && (p.scope_id ?? null) === (selectedScope.scope_id ?? null),
  ), [wiki.pages, selectedScope]);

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

  // Scope the dialog opens against. The header button uses the currently
  // selected scope; the tree's `+` button overrides this on click.
  const [dialogScope, setDialogScope] = React.useState<WikiScope | null>(null);

  // Stats
  const totalPages = allPages.length;
  const typeCounts = React.useMemo(() => {
    const c: Record<string, number> = {};
    for (const p of allPages) c[p.page_type] = (c[p.page_type] ?? 0) + 1;
    return c;
  }, [allPages]);
  const lastUpdated = allPages[0]?.updated_at;

  // Filter by tab
  const tabPages = React.useMemo(
    () => activeTab === "all" ? allPages : allPages.filter((p) => p.page_type === activeTab),
    [allPages, activeTab],
  );
  const gridPages = Math.max(1, Math.ceil(tabPages.length / GRID_SIZE));
  const shownGridPage = Math.min(gridPage, gridPages); // after a deletion there can be fewer
  const displayPages = tabPages.slice((shownGridPage - 1) * GRID_SIZE, shownGridPage * GRID_SIZE);

  if (scopes && !selectedScope) {
    return (
      <>
        <PageHeader title={t("Knowledge Wiki")} />
        <NoAccessYet />
      </>
    );
  }
  if (!scopes || !selectedScope || !user) {
    return (
      <div className="flex items-center justify-center h-32">
        <span className="material-symbols-outlined text-3xl text-muted-foreground animate-spin">
          progress_activity
        </span>
      </div>
    );
  }

  const scopeName = selectedScope.scope_type === "global" ? label("scope", "global") : selectedScope.name;
  const linkSuffix = selectedScope.scope_id
    ? `?scopeType=${selectedScope.scope_type}&scopeId=${selectedScope.scope_id}` : "";

  return (
    <>
      <PageHeader
        title={t("Knowledge Wiki")}
        description={t("Compiled knowledge from your organization's documents.")}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <WikiScopeSwitcher current={selectedScope} scopes={scopes} />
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
            {user && canCreateIn(user, selectedScope) && (
              <Button
                variant="outline"
                onClick={() => {
                  setDialogScope(null); // header button = current scope
                  setCreateOpen(true);
                }}
                className="gap-2"
                title={t("Create a new page in {scope}", { scope: scopeName })}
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

      <div className="flex-1 flex gap-0 -mx-6 md:-mx-8 lg:-mx-10 -mb-6 md:-mb-8 lg:-mb-10 min-h-0 border-t border-border">
        {/* Page Tree */}
        <WikiPageTree
          groupByScope
          activeScope={selectedScope}
          canCreateIn={(scope) => canCreateIn(user, scope)}
          onCreatePage={(scope) => {
            setDialogScope(scopes.find((s) => s.scope_type === scope.scope_type && s.scope_id === scope.scope_id) ?? null);
            setCreateOpen(true);
          }}
        />

        {/* Content */}
        <div className="flex-1 overflow-y-auto px-8 py-6">
          {loading ? (
            <div className="flex items-center justify-center h-32">
              <span className="material-symbols-outlined text-3xl text-muted-foreground animate-spin">
                progress_activity
              </span>
            </div>
          ) : indexMd ? (
            <>
              {/* Stats bar */}
              {totalPages > 0 && (
                <div className="flex flex-wrap items-center gap-3 mb-8">
                  <div className="flex items-center gap-2 bg-card border border-border rounded-xl px-4 py-2.5 shadow-sahara">
                    <span className="material-symbols-outlined text-base text-primary">article</span>
                    <span className="text-sm font-semibold text-foreground">{totalPages}</span>
                    <span className="text-xs text-muted-foreground">{t("Pages")}</span>
                  </div>
                  {Object.entries(typeCounts).sort((a, b) => b[1] - a[1]).map(([type, count]) => (
                    <div
                      key={type}
                      className="flex items-center gap-1.5 bg-card border border-border rounded-xl px-3 py-2.5 shadow-sahara"
                    >
                      <WikiTypeBadge type={type} />
                      <span className="text-xs text-muted-foreground tabular-nums">{count}</span>
                    </div>
                  ))}
                  {lastUpdated && (
                    <div className="flex items-center gap-2 bg-card border border-border rounded-xl px-4 py-2.5 shadow-sahara ml-auto">
                      <span className="material-symbols-outlined text-base text-muted-foreground">schedule</span>
                      <span className="text-xs text-muted-foreground">
                        {t("Updated {date}", {
                          date: formatDate(lastUpdated, { month: "short", day: "numeric" }),
                        })}
                      </span>
                    </div>
                  )}
                </div>
              )}

              <WikiContent markdown={indexMd} linkSuffix={linkSuffix} />

              {/* Pages grid */}
              {allPages.length > 0 && (
                <div ref={grid} className="mt-12 scroll-mt-4">
                  {/* Type tabs */}
                  <div className="flex items-center gap-1 mb-5 border-b border-border">
                    {TYPE_TABS.map((tab) => {
                      const count = tab === "all"
                        ? totalPages
                        : typeCounts[tab] ?? 0;
                      if (tab !== "all" && count === 0) return null;
                      return (
                        <button
                          key={tab}
                          onClick={() => { setActiveTab(tab); setGridPage(1); }}
                          className={`px-3 py-2 text-xs font-medium border-b-2 transition-colors ${
                            activeTab === tab
                              ? "border-primary text-primary"
                              : "border-transparent text-muted-foreground hover:text-foreground"
                          }`}
                        >
                          {tab === "all" ? t("All") : t(wikiTypeGroupLabel(tab))}
                          <span className="ml-1.5 tabular-nums text-muted-foreground">
                            {count}
                          </span>
                        </button>
                      );
                    })}
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
                    {displayPages.map((page) => {
                      const cardHref =
                        page.scope_type && page.scope_type !== "global" && page.scope_id
                          ? `/wiki/${page.slug}?scopeType=${page.scope_type}&scopeId=${page.scope_id}`
                          : `/wiki/${page.slug}`;
                      return (
                      <Link
                        key={`${page.slug}-${page.scope_type ?? "global"}-${page.scope_id ?? "none"}`}
                        href={cardHref}
                        className="group block bg-card border border-border rounded-xl p-4 hover:border-primary/40 hover:shadow-sahara transition-all"
                      >
                        <div className="flex items-start justify-between gap-2 mb-2">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <WikiTypeBadge type={page.page_type} />
                            {page.scope_type && page.scope_type !== "global" && (
                              <ScopeBadge scopeType={page.scope_type} scopeId={page.scope_id} />
                            )}
                          </div>
                          <span className="text-xs text-muted-foreground shrink-0">
                            {/* i18n-ignore: version mark, the same in both languages */}
                            v{page.version}
                          </span>
                        </div>
                        <h3 className="font-heading text-base font-normal text-foreground group-hover:text-primary transition-colors mb-1">
                          {page.title}
                        </h3>
                        {page.summary && (
                          <p className="text-xs text-muted-foreground line-clamp-2">
                            {hideRestrictedLinks(page.summary)}
                          </p>
                        )}
                        <p className="text-xs text-muted-foreground mt-3">
                          {formatDate(page.updated_at)}
                        </p>
                      </Link>
                      );
                    })}
                  </div>
                  <Pager
                    page={shownGridPage}
                    totalPages={gridPages}
                    onPageChange={(p) => { setGridPage(p); grid.current?.scrollIntoView(); }}
                  />
                </div>
              )}
            </>
          ) : (
            <EmptyState
              icon="auto_stories"
              title={t("Wiki is empty")}
              description={canManage
                ? t("Upload and compile documents to start building your knowledge wiki.")
                : t("There are no pages here that you have access to.")}
            />
          )}
        </div>
      </div>

      <WikiSearchDialog open={searchOpen} onOpenChange={setSearchOpen} />
      {canManage && (
        <WikiCreatePageDialog
          open={createOpen}
          onOpenChange={(o) => {
            setCreateOpen(o);
            if (!o) {
              setDialogScope(null);
              setPrefillTitle("");
            }
          }}
          defaultScope={dialogScope ?? selectedScope}
          scopes={scopes}
          defaultTitle={prefillTitle}
        />
      )}
    </>
  );
}
