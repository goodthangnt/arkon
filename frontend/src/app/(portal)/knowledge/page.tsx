"use client";

import { useEffect, useMemo, useRef, useState, useCallback } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { useDocumentUploads } from "@/lib/document-uploads";
import { useI18n } from "@/lib/i18n/provider";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { KnowledgeTable } from "@/components/knowledge/knowledge-table";
import { KnowledgeFilters } from "@/components/knowledge/knowledge-filters";
import { UploadDialog } from "@/components/knowledge/upload-dialog";
import type { Department, KnowledgeType, Source } from "@/components/knowledge/knowledge-table/types";
import { NoAccessYet } from "@/components/shared/restricted";
import { hasAnyAccess } from "@/lib/access";
import { useAuth } from "@/lib/auth";
import { KnowledgeTypeCards } from "@/components/types/knowledge-type-cards";
import { KnowledgeTypeDialog } from "@/components/types/knowledge-type-dialog";

type PaginatedSources = {
  items: Source[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
};

const PAGE_SIZE = 20;

/** States in which a document waits for a person: a reviewer, or the sender. */
const WAITING_STATES = ["awaiting_review", "rejected"];

export default function KnowledgePage() {
  const { t } = useI18n();
  const { user, isAdmin, canManage, canAddDocument } = useAuth();
  const [activeTab, setActiveTab] = useState("documents");
  
  const [sources, setSources] = useState<Source[]>([]);
  const [types, setTypes] = useState<KnowledgeType[]>([]);
  const [departments, setDepartments] = useState<Department[]>([]);
  const [selectedType, setSelectedType] = useState<string | null>(null);
  const [selectedDepartment, setSelectedDepartment] = useState<string | null>(null);
  // In the address, so that a notification can open the list of waiting documents
  const router = useRouter();
  const status = useSearchParams().get("status");
  const [waiting, setWaiting] = useState<Record<string, number>>({});
  const [loading, setLoading] = useState(true);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [total, setTotal] = useState(0);
  const [search, setSearch] = useState("");
  
  const { items: uploads, running: uploading } = useDocumentUploads();
  const failedUploads = uploads.filter((i) => i.status === "failed").length;
  const finishedUploads = failedUploads + uploads.filter((i) => i.status === "done").length;
  let uploadLabel = t("Upload Document");
  if (uploading) uploadLabel = t("Uploading {n} of {total}", { n: finishedUploads + 1, total: uploads.length });
  else if (failedUploads > 0) uploadLabel = t("Upload Document ({n} failed)", { n: failedUploads });

  const [typeDialogOpen, setTypeDialogOpen] = useState(false);
  const [editType, setEditType] = useState<KnowledgeType | null>(null);

  // A filter that is not offered any more, for example a deleted type, is no filter.
  // What the fields show and what the server gets is always the same.
  const typeId = types.find((type) => type.id === selectedType)?.id ?? null;
  const departmentId = departments.find((d) => d.id === selectedDepartment)?.id ?? null;
  const filterQuery = useMemo(() => {
    const params = new URLSearchParams();
    if (typeId) params.set("knowledge_type_id", typeId);
    if (departmentId) params.set("department_id", departmentId);
    if (status) params.set("status", status);
    if (search) params.set("search", search);
    return params.toString();
  }, [typeId, departmentId, status, search]);

  const newestRequest = useRef(0);
  const wantedPage = useRef(1);
  const loadSources = useCallback(async (silent: boolean, p: number): Promise<void> => {
    const request = ++newestRequest.current;
    wantedPage.current = p;
    const get = (n: number) =>
      api<PaginatedSources>(`/api/sources?${filterQuery}&page=${n}&page_size=${PAGE_SIZE}`);
    if (!silent) setLoading(true);
    try {
      let data = await get(p);
      // Everything on the last page was deleted
      if (data.items.length === 0 && p > data.total_pages) data = await get(data.total_pages);
      // An older answer can belong to another filter or page
      if (request !== newestRequest.current) return;
      setSources(data.items);
      setTotal(data.total);
      setTotalPages(data.total_pages);
      setPage(data.page);
      wantedPage.current = data.page;
    } catch {
      if (!silent && request === newestRequest.current) setSources([]);
    }
    if (request === newestRequest.current) setLoading(false);
  }, [filterQuery]);

  const loadWaiting = useCallback(async () => {
    try {
      const totals = await Promise.all(WAITING_STATES.map((state) =>
        api<PaginatedSources>(`/api/sources?status=${state}&page_size=1`).then((res) => [state, res.total])));
      setWaiting(Object.fromEntries(totals));
    } catch {
      // The list itself reports problems; the counters come back with the next load
    }
  }, []);

  useEffect(() => {
    loadWaiting();
  }, [loadWaiting]);

  // An action can take long. Its reload must ask for the filter and page of now, not of its start.
  const newestLoad = useRef(loadSources);
  useEffect(() => { newestLoad.current = loadSources; }, [loadSources]);
  const reload = (silent: boolean) => {
    newestLoad.current(silent, wantedPage.current);
    loadWaiting();
  };

  // Follow documents in progress. The next question waits for the last answer.
  const inProgress = sources.some((s) => ["pending", "processing", "plan_ready"].includes(s.status));
  const [polls, setPolls] = useState(0);
  useEffect(() => {
    if (!inProgress || loading) return;
    const timer = setTimeout(async () => {
      await loadSources(true, page);
      setPolls((n) => n + 1);
    }, 3000);
    return () => clearTimeout(timer);
  }, [inProgress, loading, loadSources, page, polls]);

  const loadMeta = useCallback(async () => {
    try {
      const [typesData, deptsData] = await Promise.all([
        api<KnowledgeType[]>("/api/knowledge-types"),
        api<Department[]>("/api/departments"),
      ]);
      setTypes(typesData);
      setDepartments(deptsData);
    } catch {
      setTypes([]);
      setDepartments([]);
    }
  }, []);

  useEffect(() => {
    loadMeta();
  }, [loadMeta]);

  // Every change of the filter, also of the search, starts again at the first page
  useEffect(() => {
    loadSources(false, 1);
  }, [loadSources]);

  const handleSearch = (q: string) => {
    if (q === search) loadSources(false, 1);
    else setSearch(q);
  };

  const handlePageChange = (p: number) => {
    setPage(p);
    loadSources(false, p);
  };

  if (user && !hasAnyAccess(user)) {
    return (
      <>
        <PageHeader title={t("Knowledge Base")} />
        <NoAccessYet />
      </>
    );
  }

  return (
    <>
      <PageHeader
        title={t("Knowledge Base")}
        description={canManage
          ? t("Manage and organize your organization's documents and categories.")
          : t("The documents that you have access to.")}
        action={
          activeTab === "documents" ? canAddDocument && (
            <Button
              onClick={() => setUploadOpen(true)}
              className="bg-primary text-primary-foreground hover:bg-primary/90"
            >
              <span className="material-symbols-outlined text-base mr-1">add</span>
              {uploadLabel}
            </Button>
          ) : (
            <Button
              onClick={() => { setEditType(null); setTypeDialogOpen(true); }}
              className="bg-primary text-primary-foreground hover:bg-primary/90"
            >
              <span className="material-symbols-outlined text-base mr-1">add</span>
              {t("Add Category")}
            </Button>
          )
        }
      />

      <Tabs value={activeTab} onValueChange={setActiveTab} className="w-full">
        {isAdmin && <TabsList className="mb-6">
          <TabsTrigger value="documents" className="gap-2">
            <span className="material-symbols-outlined text-[18px]">files</span>
            {t("Documents")}
          </TabsTrigger>
          <TabsTrigger value="types" className="gap-2">
            <span className="material-symbols-outlined text-[18px]">category</span>
            {t("Categories")}
          </TabsTrigger>
        </TabsList>}

        <TabsContent value="documents" className="mt-0 outline-none">
          <div className="flex flex-col gap-5">
            <KnowledgeFilters
              types={types}
              selectedType={typeId}
              onSelectType={setSelectedType}
              departments={departments}
              selectedDepartment={departmentId}
              onSelectDepartment={setSelectedDepartment}
            />
            <KnowledgeTable
              sources={sources}
              types={types}
              departments={departments}
              loading={loading}
              onRefresh={() => reload(false)}
              page={page}
              totalPages={totalPages}
              total={total}
              onPageChange={handlePageChange}
              search={search}
              onSearch={handleSearch}
              status={status}
              waiting={waiting}
              onStatusChange={(next) => router.replace(next ? `/knowledge?status=${next}` : "/knowledge")}
              filterQuery={filterQuery}
            />
          </div>
        </TabsContent>

        {isAdmin && <TabsContent value="types" className="mt-0 outline-none">
          <KnowledgeTypeCards
            types={types}
            loading={types.length === 0 && loading}
            onEdit={(t) => { setEditType(t); setTypeDialogOpen(true); }}
            onRefresh={loadMeta}
          />
        </TabsContent>}
      </Tabs>

      {canAddDocument && <UploadDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        types={types}
        departments={departments}
        onUploaded={() => reload(true)}
      />}

      <KnowledgeTypeDialog
        open={typeDialogOpen}
        onOpenChange={setTypeDialogOpen}
        knowledgeType={editType}
        onSaved={loadMeta}
      />
    </>
  );
}
