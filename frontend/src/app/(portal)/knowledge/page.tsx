"use client";

import { useEffect, useState, useCallback } from "react";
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
  const pageSize = 20;
  
  const { items: uploads, running: uploading } = useDocumentUploads();
  const failedUploads = uploads.filter((i) => i.status === "failed").length;
  const finishedUploads = failedUploads + uploads.filter((i) => i.status === "done").length;
  let uploadLabel = t("Upload Document");
  if (uploading) uploadLabel = t("Uploading {n} of {total}", { n: finishedUploads + 1, total: uploads.length });
  else if (failedUploads > 0) uploadLabel = t("Upload Document ({n} failed)", { n: failedUploads });

  const [typeDialogOpen, setTypeDialogOpen] = useState(false);
  const [editType, setEditType] = useState<KnowledgeType | null>(null);

  const loadSources = useCallback(async (silent = false, p = 1, s = "") => {
    if (!silent) setLoading(true);
    try {
      const params = new URLSearchParams({
        page: String(p),
        page_size: String(pageSize),
      });
      if (selectedType) {
        const matchedType = types.find((t) => t.slug === selectedType);
        if (matchedType) params.set("knowledge_type_id", matchedType.id);
      }
      if (selectedDepartment) params.set("department_id", selectedDepartment);
      if (status) params.set("status", status);
      if (s) params.set("search", s);

      const data = await api<PaginatedSources>(`/api/sources?${params}`);
      setSources(data.items);
      setTotal(data.total);
      setTotalPages(data.total_pages);
      setPage(data.page);
    } catch {
      if (!silent) setSources([]);
    } finally {
      if (!silent) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedType, selectedDepartment, types, status]);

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

  const reload = (silent: boolean) => {
    loadSources(silent, page, search);
    loadWaiting();
  };

  // Polling cho trạng thái tài liệu
  useEffect(() => {
    const hasPending = sources.some((s) => s.status === "pending" || s.status === "processing" || s.status === "plan_ready");
    if (!hasPending) return;

    const interval = setInterval(() => {
      loadSources(true, page, search);
    }, 3000);

    return () => clearInterval(interval);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sources, loadSources]);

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

  useEffect(() => {
    loadSources(false, 1, search);
    // A new search loads the list itself
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadSources]);

  const handleSearch = (q: string) => {
    setSearch(q);
    setPage(1);
    loadSources(false, 1, q);
  };

  const handlePageChange = (p: number) => {
    setPage(p);
    loadSources(false, p, search);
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
          <div className="grid grid-cols-1 lg:grid-cols-4 gap-6">
            <div className="lg:col-span-1">
              <KnowledgeFilters
                types={types}
                selectedType={selectedType}
                onSelectType={setSelectedType}
                departments={departments}
                selectedDepartment={selectedDepartment}
                onSelectDepartment={setSelectedDepartment}
              />
            </div>
            <div className="lg:col-span-3">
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
              />
            </div>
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
