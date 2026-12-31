"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";
import { api } from "@/lib/api";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import { BarList, LineChart } from "@/components/stats/charts";
import { WikiStatusBadge } from "@/components/wiki/wiki-status-badge";
import WikiIndexPage from "./wiki/page";
import { msg, type Message } from "@/lib/i18n/dictionary";
import { useI18n, type I18n } from "@/lib/i18n/provider";

/* ──────────────────────────────────────────────────────────────────────── */
/* Types                                                                    */
/* ──────────────────────────────────────────────────────────────────────── */

type TimeSeriesPoint = {
  date: string;
  value: number | null;
  dimensions?: Record<string, unknown> | null;
  items?: Array<Record<string, unknown>> | null;
};

type SectionResponse = {
  from_date: string;
  to_date: string;
  series: Record<string, TimeSeriesPoint[]>;
  latest: Record<string, number | null>;
  latest_lists: Record<string, Array<Record<string, unknown>>>;
};

type OverviewResponse = {
  as_of: string;
  kpis: Record<string, number | null>;
  top_gap_topic: { normalized?: string; count?: number; samples?: string[] } | null;
  top_contributor: { name?: string; count?: number; author_id?: string } | null;
};

type GapItem = {
  normalized: string;
  count: number;
  samples: string[];
  requester_ids: string[];
};

type TabKey = "overview" | "content" | "contribution" | "usage" | "gaps" | "diagnostics";

type DeadLinkItem = {
  from_slug: string;
  from_title: string;
  to_slug: string;
};

type OrphanItem = {
  slug: string;
  title: string;
  status: string;
};

type ContradictionItem = {
  slug: string;
  title: string;
};

type LintResponse = {
  dead_links: DeadLinkItem[];
  orphans: OrphanItem[];
  contradictions: ContradictionItem[];
};

/* ──────────────────────────────────────────────────────────────────────── */
/* Helpers                                                                  */
/* ──────────────────────────────────────────────────────────────────────── */

function isoDaysAgo(n: number): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() - n);
  return d.toISOString().slice(0, 10);
}

function fmtNumber({ formatNumber }: I18n, n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1000 || Number.isInteger(n)) return formatNumber(n);
  return formatNumber(n, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
}

function fmtDuration({ t, formatNumber }: I18n, seconds: number | null | undefined): string {
  if (!seconds || !Number.isFinite(seconds)) return "—";
  const oneDigit = (n: number) => formatNumber(n, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  if (seconds < 60) return t("{n}s", { n: formatNumber(seconds, { maximumFractionDigits: 0 }) });
  if (seconds < 3600) return t("{n}m", { n: oneDigit(seconds / 60) });
  if (seconds < 86400) return t("{n}h", { n: oneDigit(seconds / 3600) });
  return t("{n}d", { n: oneDigit(seconds / 86400) });
}

/** Local midnight, so that the day does not shift with the timezone. */
const dayStart = (date: string) => `${date}T00:00:00`;

const TABS: { key: TabKey; label: Message }[] = [
  { key: "overview", label: msg("Overview") },
  { key: "content", label: msg("Content") },
  { key: "contribution", label: msg("Contribution") },
  { key: "usage", label: msg("Usage") },
  { key: "gaps", label: msg("Gaps") },
  { key: "diagnostics", label: msg("Linter") },
];

/** The labels call these three "Page"; the chart has to tell them apart. */
const PAGE_TYPES: Record<string, Message> = {
  entity: msg("Entity"),
  concept: msg("Concept"),
  topic: msg("Topic"),
  unknown: msg("Unknown"),
};

const DRAFT_SOURCES: Record<string, Message> = {
  web_ui: msg("Web portal"),
  mcp_claude_desktop: msg("Claude Desktop (MCP)"),
  unknown: msg("Unknown"),
};

/** The server writes "(unknown)" for people whose account no longer exists. */
function namedPeople({ t }: I18n, items: Array<Record<string, unknown>>): Array<Record<string, unknown>> {
  return items.map((item) => (item.name === "(unknown)" ? { ...item, name: t("(unknown)") } : item));
}

/* ──────────────────────────────────────────────────────────────────────── */
/* KPI card                                                                 */
/* ──────────────────────────────────────────────────────────────────────── */

function KpiCard({
  label,
  value,
  hint,
  icon,
  tone = "default",
}: {
  label: string;
  value: string;
  hint?: string;
  icon?: string;
  tone?: "default" | "warn" | "good";
}) {
  const toneCls =
    tone === "warn"
      ? "border-amber-500/20 bg-amber-50/40"
      : tone === "good"
      ? "border-emerald-500/20 bg-emerald-50/30"
      : "border-border bg-card";
  return (
    <div className={`rounded-xl border p-3 ${toneCls}`}>
      <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide text-muted-foreground">
        {icon && <span className="material-symbols-outlined text-[14px]">{icon}</span>}
        <span>{label}</span>
      </div>
      <div className="mt-1 text-2xl font-semibold tabular-nums">{value}</div>
      {hint && <div className="mt-0.5 text-[11px] text-muted-foreground">{hint}</div>}
    </div>
  );
}

/* ──────────────────────────────────────────────────────────────────────── */
/* Main Dashboard Page Component                                            */
/* ──────────────────────────────────────────────────────────────────────── */

export default function DashboardPage() {
  const { t, formatDate } = useI18n();
  const { user } = useAuth();
  const router = useRouter();

  const [tab, setTab] = useState<TabKey>("overview");
  const [fromDate, setFromDate] = useState<string>(isoDaysAgo(30));
  const [toDate, setToDate] = useState<string>(isoDaysAgo(1));
  const [loading, setLoading] = useState(false);
  const [backfilling, setBackfilling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [content, setContent] = useState<SectionResponse | null>(null);
  const [contribution, setContribution] = useState<SectionResponse | null>(null);
  const [usage, setUsage] = useState<SectionResponse | null>(null);
  const [gaps, setGaps] = useState<{ items: GapItem[] } | null>(null);
  const [lint, setLint] = useState<LintResponse | null>(null);

  const range = useMemo(() => `from=${fromDate}&to=${toDate}`, [fromDate, toDate]);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [ov, ct, cb, us, gp, ln] = await Promise.all([
        api<OverviewResponse>(`/api/admin/stats/overview`),
        api<SectionResponse>(`/api/admin/stats/content?${range}`),
        api<SectionResponse>(`/api/admin/stats/contribution?${range}`),
        api<SectionResponse>(`/api/admin/stats/usage?${range}`),
        api<{ items: GapItem[] }>(`/api/admin/stats/gaps?${range}&limit=50`),
        api<LintResponse>(`/api/wiki/lint`),
      ]);
      setOverview(ov);
      setContent(ct);
      setContribution(cb);
      setUsage(us);
      setGaps(gp);
      setLint(ln);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to load statistics"));
    } finally {
      setLoading(false);
    }
  }, [range, t]);

  useEffect(() => {
    if (user && user.role === "admin") {
      loadAll();
    }
  }, [loadAll, user]);

  const triggerBackfill = async () => {
    setBackfilling(true);
    try {
      await api(`/api/admin/stats/rollup?target=${toDate}`, { method: "POST" });
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Backfill failed"));
    } finally {
      setBackfilling(false);
    }
  };

  const exportCsv = (section: Exclude<TabKey, "overview">) => {
    const base = process.env.NEXT_PUBLIC_API_URL || "http://localhost:5055";
    const token = typeof window !== "undefined" ? localStorage.getItem("arkon_token") : null;
    if (!token) return;
    fetch(`${base}/api/admin/stats/export/${section}.csv?${range}`, {
      headers: { Authorization: `Bearer ${token}` }, // i18n-ignore: HTTP header
    })
      .then((r) => r.blob())
      .then((blob) => {
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `stats_${section}_${fromDate}_${toDate}.csv`;
        a.click();
        URL.revokeObjectURL(url);
      });
  };

  if (!user) {
    return <LoadingTransition />;
  }

  if (user.role !== "admin") {
    return <WikiIndexPage />;
  }

  return (
    <>
      <PageHeader
        title={t("Statistics & Diagnostics")}
        description={t("Measure knowledge health, contribution velocity, knowledge gaps, and monitor active MCP queries.")}
        action={
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => loadAll()} disabled={loading}>
              <span className={`material-symbols-outlined text-base mr-2 ${loading ? "animate-spin" : ""}`}>
                refresh
              </span>
              {t("Refresh")}
            </Button>
            <Button variant="outline" onClick={triggerBackfill} disabled={backfilling}>
              <span className={`material-symbols-outlined text-base mr-2 ${backfilling ? "animate-spin" : ""}`}>
                calculate
              </span>
              {backfilling ? t("Computing…") : t("Rollup {date}", { date: formatDate(dayStart(toDate)) })}
            </Button>
          </div>
        }
      />

      {/* Filter bar */}
      <div className="mt-4 flex flex-wrap items-end gap-3 rounded-xl border bg-card p-3">
        <div>
          <label className="block text-[11px] uppercase tracking-wide text-muted-foreground mb-1">{t("From")}</label>
          <input
            type="date"
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
            className="h-9 rounded-md border bg-background px-2 text-sm"
          />
        </div>
        <div>
          <label className="block text-[11px] uppercase tracking-wide text-muted-foreground mb-1">{t("To")}</label>
          <input
            type="date"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
            className="h-9 rounded-md border bg-background px-2 text-sm"
          />
        </div>
        <div className="flex flex-wrap gap-1 ml-auto">
          {TABS.map(({ key, label }) => (
            <button
              key={key}
              onClick={() => setTab(key)}
              className={`px-3 h-9 text-sm rounded-md border transition-colors ${
                tab === key ? "bg-foreground text-background border-foreground" : "bg-background hover:bg-black/[0.03]"
              }`}
            >
              {t(label)}
            </button>
          ))}
        </div>
      </div>

      {error && (
        <div className="mt-4 text-sm text-destructive bg-destructive/10 px-4 py-3 rounded-lg flex items-center gap-2">
          <span className="material-symbols-outlined text-base">error</span>
          {error}
        </div>
      )}

      <div className="mt-4">
        {tab === "overview" && <OverviewTab data={overview} />}
        {tab === "content" && <ContentTab data={content} onExport={() => exportCsv("content")} />}
        {tab === "contribution" && <ContributionTab data={contribution} onExport={() => exportCsv("contribution")} />}
        {tab === "usage" && <UsageTab data={usage} onExport={() => exportCsv("usage")} />}
        {tab === "gaps" && <GapsTab data={gaps} onExport={() => exportCsv("gaps")} />}
        {tab === "diagnostics" && <DiagnosticsTab data={lint} loading={loading} />}
      </div>
    </>
  );
}

function LoadingTransition() {
  const { t } = useI18n();
  return (
    <div className="flex min-h-[60vh] flex-col items-center justify-center p-6 text-center">
      <div className="relative flex flex-col items-center gap-6 rounded-2xl border border-white/[0.08] bg-black/20 p-12 backdrop-blur-xl shadow-2xl transition-all duration-300">
        <div className="absolute -inset-1 rounded-2xl bg-gradient-to-r from-primary/30 to-violet-500/30 opacity-30 blur-lg transition-all"></div>
        <div className="relative h-12 w-12">
          <div className="absolute inset-0 rounded-full border-2 border-muted/30"></div>
          <div className="absolute inset-0 rounded-full border-2 border-t-primary border-r-primary animate-spin" style={{ animationDuration: '0.8s' }}></div>
        </div>
        <div className="space-y-2 z-10">
          <h2 className="text-lg font-semibold tracking-wide text-foreground animate-pulse">
            {t("Resolving Workspace Scope")}
          </h2>
          <p className="text-xs text-muted-foreground max-w-[280px]">
            {t("Loading data and resolving workspace scope...")}
          </p>
        </div>
      </div>
    </div>
  );
}

/* ──────────────────────────────────────────────────────────────────────── */
/* Tabs                                                                     */
/* ──────────────────────────────────────────────────────────────────────── */

function OverviewTab({ data }: { data: OverviewResponse | null }) {
  const i18n = useI18n();
  const { t, formatDate } = i18n;
  if (!data) return <SkeletonGrid />;
  const k = data.kpis;
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <KpiCard label={t("Total wiki pages")} value={fmtNumber(i18n, k["wiki.pages.total"])} icon="auto_stories" />
        <KpiCard
          label={t("Stale pages (30d)")}
          value={fmtNumber(i18n, k["wiki.pages.stale_30d"])}
          icon="hourglass_empty"
          tone={k["wiki.pages.stale_30d"] && k["wiki.pages.stale_30d"]! > 0 ? "warn" : "default"}
        />
        <KpiCard label={t("Orphan pages")} value={fmtNumber(i18n, k["wiki.pages.orphan"])} icon="link_off" tone={k["wiki.pages.orphan"] && k["wiki.pages.orphan"]! > 0 ? "warn" : "default"} />
        <KpiCard label={t("Pages updated today")} value={fmtNumber(i18n, k["wiki.pages.updated"])} icon="edit_note" />
        <KpiCard label={t("Drafts pending")} value={fmtNumber(i18n, k["draft.pending"])} icon="rate_review" />
        <KpiCard label={t("Avg time-to-review")} value={fmtDuration(i18n, k["draft.time_to_review_avg_seconds"])} icon="schedule" />
        <KpiCard label={t("Plans awaiting review")} value={fmtNumber(i18n, k["compile_plan.pending_review"])} icon="task_alt" />
        <KpiCard label={t("Denied access (today)")} value={fmtNumber(i18n, k["audit.denied"])} icon="block" tone={k["audit.denied"] && k["audit.denied"]! > 0 ? "warn" : "default"} />
        <KpiCard label={t("MCP active users (today)")} value={fmtNumber(i18n, k["mcp.active_users"])} icon="person" />
        <KpiCard label={t("MCP WAU")} value={fmtNumber(i18n, k["mcp.weekly_active_users"])} icon="group" />
        <KpiCard label={t("MCP queries (today)")} value={fmtNumber(i18n, k["mcp.queries.total"])} icon="search" />
        <KpiCard
          label={t("Zero-result queries (today)")}
          value={fmtNumber(i18n, k["mcp.queries.zero_result"])}
          icon="search_off"
          tone={k["mcp.queries.zero_result"] && k["mcp.queries.zero_result"]! > 0 ? "warn" : "default"}
        />
      </div>

      <div className="grid md:grid-cols-2 gap-4">
        <div className="rounded-xl border bg-card p-4">
          <div className="text-sm font-medium mb-2">{t("Top knowledge gap")}</div>
          {data.top_gap_topic ? (
            <>
              <div className="text-lg">{data.top_gap_topic.normalized || "—"}</div>
              <div className="text-xs text-muted-foreground mt-1">
                {t(data.top_gap_topic.count === 1 ? "Asked {n} time. Sample: “{sample}”" : "Asked {n} times. Sample: “{sample}”", {
                  n: data.top_gap_topic.count ?? 0,
                  sample: data.top_gap_topic.samples?.[0] || "",
                })}
              </div>
            </>
          ) : (
            <div className="text-sm text-muted-foreground">{t("No zero-result queries — KB is covering everything.")}</div>
          )}
        </div>
        <div className="rounded-xl border bg-card p-4">
          <div className="text-sm font-medium mb-2">{t("Top contributor (last 30d)")}</div>
          {data.top_contributor ? (
            <>
              <div className="text-lg">{data.top_contributor.name === "(unknown)" ? t("(unknown)") : data.top_contributor.name || "—"}</div>
              <div className="text-xs text-muted-foreground mt-1">
                {data.top_contributor.count === 1
                  ? t("{n} draft submitted", { n: 1 })
                  : t("{n} drafts submitted", { n: data.top_contributor.count ?? 0 })}
              </div>
            </>
          ) : (
            <div className="text-sm text-muted-foreground">{t("No drafts in the window.")}</div>
          )}
        </div>
      </div>

      <div className="text-[11px] text-muted-foreground">{t("As of {date}", { date: formatDate(dayStart(data.as_of)) })}</div>
    </div>
  );
}

function Card({ title, action, children }: { title: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="rounded-xl border bg-card p-4">
      <div className="flex items-center justify-between mb-3">
        <div className="text-sm font-medium">{title}</div>
        {action}
      </div>
      {children}
    </div>
  );
}

function seriesPoints(data: SectionResponse | null, key: string): { date: string; value: number | null }[] {
  if (!data) return [];
  return (data.series[key] || []).map((p) => ({ date: p.date, value: p.value }));
}

function ExportButton({ onClick }: { onClick: () => void }) {
  const { t } = useI18n();
  return (
    <button onClick={onClick} className="text-xs text-muted-foreground hover:text-foreground underline-offset-2 hover:underline">
      {t("Export CSV")}
    </button>
  );
}

function ContentTab({ data, onExport }: { data: SectionResponse | null; onExport: () => void }) {
  const { t, label } = useI18n();
  if (!data) return <SkeletonGrid />;
  const byType = data.latest_lists["wiki.pages.by_type"] || [];
  const topPages = data.latest_lists["wiki.top_pages"] || [];
  return (
    <div className="space-y-4">
      <div className="grid md:grid-cols-2 gap-4">
        <Card title={t("Pages updated per day")}><LineChart data={seriesPoints(data, "wiki.pages.updated")} /></Card>
        <Card title={t("Revisions per day")}><LineChart data={seriesPoints(data, "wiki.revisions.daily")} color="#c2652a" /></Card>
        <Card title={t("Stale pages (>30d, snapshot)")}><LineChart data={seriesPoints(data, "wiki.pages.stale_30d")} color="#a04848" /></Card>
        <Card title={t("Orphan pages (snapshot)")}><LineChart data={seriesPoints(data, "wiki.pages.orphan")} color="#8a6dba" /></Card>
      </div>
      <div className="grid md:grid-cols-2 gap-4">
        <Card title={t("Pages by type")}>
          <BarList items={byType.map((b) => {
            const type = String((b.dimensions as { page_type?: string } | null)?.page_type || b.page_type || "—");
            return {
              name: Object.hasOwn(PAGE_TYPES, type) ? t(PAGE_TYPES[type]) : label("wikiPageType", type),
              count: Number(b.count ?? 0),
            };
          })} />
        </Card>
        <Card title={t("Top edited pages")} action={<ExportButton onClick={onExport} />}>
          <BarList items={topPages.map((p) => ({ name: p.title || p.slug, count: Number(p.revisions ?? 0) }))} />
        </Card>
      </div>
    </div>
  );
}

function ContributionTab({ data, onExport }: { data: SectionResponse | null; onExport: () => void }) {
  const i18n = useI18n();
  const { t, label } = i18n;
  if (!data) return <SkeletonGrid />;
  const topAuthors = data.latest_lists["draft.top_contributors"] || [];
  const topReviewers = data.latest_lists["draft.top_reviewers"] || [];
  const bySource = data.latest_lists["draft.created.by_source"] || [];
  return (
    <div className="space-y-4">
      <div className="grid md:grid-cols-2 gap-4">
        <Card title={t("Drafts created per day")}><LineChart data={seriesPoints(data, "draft.created")} /></Card>
        <Card title={t("Drafts approved / rejected")}>
          <LineChart data={seriesPoints(data, "draft.approved")} color="#3d8a4e" label={label("draftStatus", "approved")} />
          <LineChart data={seriesPoints(data, "draft.rejected")} color="#a04848" label={label("draftStatus", "rejected")} />
        </Card>
        <Card title={t("Pending drafts (snapshot)")}><LineChart data={seriesPoints(data, "draft.pending")} color="#c2652a" /></Card>
        <Card title={t("Avg time-to-review (seconds)")}>
          <LineChart data={seriesPoints(data, "draft.time_to_review_avg_seconds")} />
        </Card>
      </div>
      <div className="grid md:grid-cols-3 gap-4">
        <Card title={t("Top contributors")} action={<ExportButton onClick={onExport} />}>
          <BarList items={namedPeople(i18n, topAuthors)} labelKey="name" valueKey="count" />
        </Card>
        <Card title={t("Top reviewers")}>
          <BarList items={namedPeople(i18n, topReviewers)} labelKey="name" valueKey="count" />
        </Card>
        <Card title={t("By source")}>
          <BarList
            items={bySource.map((b) => {
              const source = (b.dimensions as { source?: string } | null)?.source || "—";
              return {
                name: Object.hasOwn(DRAFT_SOURCES, source) ? t(DRAFT_SOURCES[source]) : source,
                count: Number(b.count ?? 0),
              };
            })}
          />
        </Card>
      </div>
    </div>
  );
}

function UsageTab({ data, onExport }: { data: SectionResponse | null; onExport: () => void }) {
  const i18n = useI18n();
  const { t } = i18n;
  if (!data) return <SkeletonGrid />;
  const byTool = data.latest_lists["mcp.queries.by_tool"] || [];
  const topEmp = data.latest_lists["mcp.top_employees"] || [];
  return (
    <div className="space-y-4">
      <div className="grid md:grid-cols-2 gap-4">
        <Card title={t("MCP queries per day")}><LineChart data={seriesPoints(data, "mcp.queries.total")} /></Card>
        <Card title={t("Zero-result queries")}><LineChart data={seriesPoints(data, "mcp.queries.zero_result")} color="#a04848" /></Card>
        <Card title={t("Daily active users")}><LineChart data={seriesPoints(data, "mcp.active_users")} color="#3d8a4e" /></Card>
        <Card title={t("Avg latency (ms)")}><LineChart data={seriesPoints(data, "mcp.latency_ms_avg")} color="#8a6dba" /></Card>
      </div>
      <div className="grid md:grid-cols-2 gap-4">
        <Card title={t("Queries by tool")} action={<ExportButton onClick={onExport} />}>
          <BarList items={byTool as Array<Record<string, unknown>>} labelKey="tool_name" valueKey="count" />
        </Card>
        <Card title={t("Top employees by query count")}>
          <BarList items={namedPeople(i18n, topEmp)} labelKey="name" valueKey="count" />
        </Card>
      </div>
    </div>
  );
}

function GapsTab({ data, onExport }: { data: { items: GapItem[] } | null; onExport: () => void }) {
  const { t, formatNumber } = useI18n();
  if (!data) return <SkeletonGrid />;
  if (!data.items.length) {
    return (
      <div className="rounded-xl border bg-card p-8 text-center text-sm text-muted-foreground">
        {t("No zero-result queries in this window — your KB is covering what people search for.")}
      </div>
    );
  }
  return (
    <div className="rounded-xl border bg-card overflow-hidden">
      <div className="flex items-center justify-between px-4 py-3 border-b">
        <div className="text-sm font-medium">{t("Top knowledge gaps (zero-result queries)")}</div>
        <ExportButton onClick={onExport} />
      </div>
      <table className="w-full text-sm">
        <thead className="text-[11px] uppercase tracking-wide text-muted-foreground bg-black/[0.02]">
          <tr>
            <th className="text-left px-4 py-2 font-medium">{t("Topic (normalized)")}</th>
            <th className="text-right px-4 py-2 font-medium">{t("Count")}</th>
            <th className="text-left px-4 py-2 font-medium">{t("Sample queries")}</th>
            <th className="text-right px-4 py-2 font-medium">{t("Action")}</th>
          </tr>
        </thead>
        <tbody>
          {data.items.map((g, i) => (
            <tr key={i} className="border-t hover:bg-black/[0.02]">
              <td className="px-4 py-2 font-medium">{g.normalized}</td>
              <td className="px-4 py-2 text-right tabular-nums">{formatNumber(g.count)}</td>
              <td className="px-4 py-2 text-xs text-muted-foreground">
                {g.samples.slice(0, 2).map((s, idx) => (
                  <div key={idx} className="truncate max-w-[420px]">“{s}”</div>
                ))}
              </td>
              <td className="px-4 py-2 text-right">
                <a
                  href={`/wiki?new=1&title=${encodeURIComponent(g.samples[0] || g.normalized)}`}
                  className="text-xs text-foreground/80 hover:text-foreground underline-offset-2 hover:underline"
                >
                  {t("Create draft →")}
                </a>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SkeletonGrid() {
  return (
    <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
      {Array.from({ length: 8 }).map((_, i) => (
        <div key={i} className="h-24 rounded-xl border bg-card animate-pulse" />
      ))}
    </div>
  );
}

function DiagnosticsTab({ data, loading }: { data: LintResponse | null; loading?: boolean }) {
  const { t, rich, formatNumber } = useI18n();
  if (loading || !data) return <SkeletonGrid />;

  const { dead_links = [], orphans = [], contradictions = [] } = data;
  const totalErrors = dead_links.length + orphans.length + contradictions.length;

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className={`rounded-xl border p-4 ${dead_links.length > 0 ? "border-amber-500/20 bg-amber-50/40" : "border-border bg-card"}`}>
          <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide text-muted-foreground">
            <span className="material-symbols-outlined text-[16px] text-amber-600">link_off</span>
            <span>{t("Dead Links")}</span>
          </div>
          <div className="mt-1 text-2xl font-semibold tabular-nums">{formatNumber(dead_links.length)}</div>
          <div className="mt-0.5 text-xs text-muted-foreground">{t("Broken internal links pointing to non-existent wiki pages.")}</div>
        </div>

        <div className={`rounded-xl border p-4 ${orphans.length > 0 ? "border-[#c2652a]/20 bg-[#c2652a]/5" : "border-border bg-card"}`}>
          <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide text-muted-foreground">
            <span className="material-symbols-outlined text-[16px] text-amber-600">article</span>
            <span>{t("Orphan Pages")}</span>
          </div>
          <div className="mt-1 text-2xl font-semibold tabular-nums">{formatNumber(orphans.length)}</div>
          <div className="mt-0.5 text-xs text-muted-foreground">{t("Wiki pages that have no incoming links from other pages.")}</div>
        </div>

        <div className={`rounded-xl border p-4 ${contradictions.length > 0 ? "border-red-500/20 bg-red-50/40" : "border-border bg-card"}`}>
          <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide text-muted-foreground">
            <span className="material-symbols-outlined text-[16px] text-red-500">warning</span>
            <span>{t("Contradictions")}</span>
          </div>
          <div className="mt-1 text-2xl font-semibold tabular-nums">{formatNumber(contradictions.length)}</div>
          <div className="mt-0.5 text-xs text-muted-foreground">{t("Wiki pages containing logical conflicts identified by AI Verifier.")}</div>
        </div>
      </div>

      {totalErrors === 0 ? (
        <div className="rounded-xl border border-emerald-500/20 bg-emerald-50/30 p-8 text-center text-sm text-emerald-800 flex flex-col items-center justify-center gap-2">
          <span className="material-symbols-outlined text-4xl text-emerald-600">check_circle</span>
          <div className="font-semibold text-base">{t("Knowledge Base is perfectly healthy!")}</div>
          <p className="text-xs text-emerald-700/80 max-w-md">{t("No dead links, orphan pages, or logical contradictions were detected in your flat wiki workspace.")}</p>
        </div>
      ) : (
        <div className="space-y-6">
          {/* Dead Links Panel */}
          {dead_links.length > 0 && (
            <div className="rounded-xl border bg-card overflow-hidden">
              <div className="flex items-center gap-2 px-4 py-3 border-b bg-amber-500/5">
                <span className="material-symbols-outlined text-[18px] text-amber-600">link_off</span>
                <div className="text-sm font-medium text-amber-900">{t("Dead Links")}</div>
                <span className="ml-auto text-xs font-mono px-2 py-0.5 rounded-full bg-amber-500/10 text-amber-800 font-semibold">{dead_links.length === 1 ? t("{n} error", { n: 1 }) : t("{n} errors", { n: dead_links.length })}</span>
              </div>
              <table className="w-full text-sm">
                <thead className="text-[11px] uppercase tracking-wide text-muted-foreground bg-black/[0.02]">
                  <tr className="border-b">
                    <th className="text-left px-4 py-2 font-medium">{t("Source Page")}</th>
                    <th className="text-left px-4 py-2 font-medium">{t("Broken Target Link")}</th>
                    <th className="text-right px-4 py-2 font-medium">{t("Action")}</th>
                  </tr>
                </thead>
                <tbody>
                  {dead_links.map((link, idx) => (
                    <tr key={idx} className="border-b hover:bg-black/[0.01]">
                      <td className="px-4 py-3">
                        <a
                           href={`/wiki/${link.from_slug}`}
                          className="font-medium text-foreground hover:underline"
                        >
                          {link.from_title}
                        </a>
                        <div className="text-[10px] text-muted-foreground font-mono">{t("slug: {slug}", { slug: link.from_slug })}</div>
                      </td>
                      <td className="px-4 py-3 text-destructive font-mono text-xs font-semibold">
                        {`[[${link.to_slug}]]`}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <a
                          href={`/wiki/${link.from_slug}?edit=1`}
                          className="inline-flex items-center gap-1 text-xs text-foreground/80 hover:text-foreground font-medium underline-offset-4 hover:underline"
                        >
                          <span className="material-symbols-outlined text-[14px]">edit</span>
                          {t("Edit Source →")}
                        </a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* Orphan Pages Panel */}
          {orphans.length > 0 && (
            <div className="rounded-xl border bg-card overflow-hidden">
              <div className="flex items-center gap-2 px-4 py-3 border-b bg-[#c2652a]/5">
                <span className="material-symbols-outlined text-[18px] text-[#c2652a]">article</span>
                <div className="text-sm font-medium text-[#c2652a]">{t("Orphan Pages")}</div>
                <span className="ml-auto text-xs font-mono px-2 py-0.5 rounded-full bg-[#c2652a]/10 text-[#c2652a] font-semibold">{orphans.length === 1 ? t("{n} page", { n: 1 }) : t("{n} pages", { n: orphans.length })}</span>
              </div>
              <table className="w-full text-sm">
                <thead className="text-[11px] uppercase tracking-wide text-muted-foreground bg-black/[0.02]">
                  <tr className="border-b">
                    <th className="text-left px-4 py-2 font-medium">{t("Page Title")}</th>
                    <th className="text-left px-4 py-2 font-medium">{t("Status")}</th>
                    <th className="text-right px-4 py-2 font-medium">{t("Action")}</th>
                  </tr>
                </thead>
                <tbody>
                  {orphans.map((orphan, idx) => (
                    <tr key={idx} className="border-b hover:bg-black/[0.01]">
                      <td className="px-4 py-3">
                        <a
                          href={`/wiki/${orphan.slug}`}
                          className="font-medium text-foreground hover:underline"
                        >
                          {orphan.title}
                        </a>
                        <div className="text-[10px] text-muted-foreground font-mono">{t("slug: {slug}", { slug: orphan.slug })}</div>
                      </td>
                      <td className="px-4 py-3">
                        <WikiStatusBadge status={orphan.status} />
                      </td>
                      <td className="px-4 py-3 text-right">
                        <a
                          href={`/wiki/${orphan.slug}`}
                          className="inline-flex items-center gap-1 text-xs text-foreground/80 hover:text-foreground font-medium underline-offset-4 hover:underline"
                        >
                          <span className="material-symbols-outlined text-[14px]">visibility</span>
                          {t("View Page →")}
                        </a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* Contradiction Pages Panel */}
          {contradictions.length > 0 && (
            <div className="rounded-xl border bg-card overflow-hidden">
              <div className="flex items-center gap-2 px-4 py-3 border-b bg-red-500/5">
                <span className="material-symbols-outlined text-[18px] text-red-600">warning</span>
                <div className="text-sm font-medium text-red-900">{t("Knowledge Contradictions")}</div>
                <span className="ml-auto text-xs font-mono px-2 py-0.5 rounded-full bg-red-500/10 text-red-800 font-semibold">{contradictions.length === 1 ? t("{n} issue", { n: 1 }) : t("{n} issues", { n: contradictions.length })}</span>
              </div>
              <table className="w-full text-sm">
                <thead className="text-[11px] uppercase tracking-wide text-muted-foreground bg-black/[0.02]">
                  <tr className="border-b">
                    <th className="text-left px-4 py-2 font-medium">{t("Conflicted Page")}</th>
                    <th className="text-left px-4 py-2 font-medium">{t("Error Details")}</th>
                    <th className="text-right px-4 py-2 font-medium">{t("Action")}</th>
                  </tr>
                </thead>
                <tbody>
                  {contradictions.map((node, idx) => (
                    <tr key={idx} className="border-b hover:bg-black/[0.01]">
                      <td className="px-4 py-3 font-medium">
                        <a
                          href={`/wiki/${node.slug}`}
                          className="text-foreground hover:underline"
                        >
                          {node.title}
                        </a>
                        <div className="text-[10px] text-muted-foreground font-mono">{t("slug: {slug}", { slug: node.slug })}</div>
                      </td>
                      <td className="px-4 py-3 text-xs text-red-700/80">
                        {rich("Detected a {badge} alert badge pinned on this page by the AI Verifier.", {
                          badge: (
                            <code className="bg-red-50 px-1.5 py-0.5 border border-red-200/50 rounded font-mono text-[10px] text-red-600">[!contradiction]</code>
                          ),
                        })}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <a
                          href={`/wiki/${node.slug}`}
                          className="inline-flex items-center gap-1 text-xs text-foreground/80 hover:text-foreground font-medium underline-offset-4 hover:underline"
                        >
                          <span className="material-symbols-outlined text-[14px]">rule</span>
                          {t("Review Contradiction →")}
                        </a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
