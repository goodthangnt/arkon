"use client";

import { useEffect, useState, useCallback, useRef } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { canUploadAnywhere } from "@/lib/access";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/shared/empty-state";
import { Skill } from "@/components/skills/skill-card";
import { SkillTable } from "@/components/skills/skill-table";
import { UploadSkillDialog } from "@/components/skills/upload-skill-dialog";
import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n/provider";
import { SkillSidebarFilters } from "@/components/skills/skill-sidebar-filters";
import { ApproveContributionDialog } from "@/components/skills/approve-contribution-dialog";
import { PendingContributionsSidebar, type PendingContribution } from "@/components/skills/pending-contributions-sidebar";
import { SkillContributeDialog as ContributeDialog } from "@/components/skills/skill-contribute-dialog";
import { SkillEditor } from "@/components/skills/skill-editor";
import { MySkillContributions as MyContributions } from "@/components/skills/my-skill-contributions";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import "./skills.css";

type SkillListResponse = {
  items: Skill[];
  total: number;
};

type Department = {
  id: string;
  name: string;
};

const LIMIT = 2000;

export default function SkillsPage() {
  const router = useRouter();
  const { user } = useAuth();
  const canCreate = !!user && canUploadAnywhere(user);
  const { t, rich } = useI18n();
  const [skills, setSkills] = useState<Skill[]>([]);
  const [total, setTotal] = useState(0);
  const [allDepartments, setAllDepartments] = useState<Department[]>([]);
  const [loading, setLoading] = useState(true);

  // Selection state

  // Filters state
  const [search, setSearch] = useState("");
  const [selectedDepartment, setSelectedDepartment] = useState<string | null>(null);
  const [types, setTypes] = useState<Department[]>([]);
  const [selectedType, setSelectedType] = useState<string | null>(null);
  const [activeContributionId, setActiveContributionId] = useState<string | null>(null);
  const [reviewContributionId, setReviewContributionId] = useState<string | null>(null);
  const [approving, setApproving] = useState<PendingContribution | null>(null);
  const [pendingContributions, setPendingContributions] = useState<PendingContribution[]>([]);
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  const loadSkills = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      if (search) params.set("q", search);
      if (selectedDepartment) params.set("department_id", selectedDepartment);
      if (selectedType) params.set("knowledge_type_id", selectedType);
      params.set("limit", String(LIMIT));

      const data = await api<SkillListResponse>(`/api/skills?${params.toString()}`);
      setSkills(data.items);
      setTotal(data.total);
    } catch (err) {
      console.error("Failed to load skills:", err);
      setSkills([]);
    } finally {
      setLoading(false);
    }
  }, [search, selectedDepartment, selectedType]);


  const loadAllDepartments = useCallback(async () => {
    try {
      const data = await api<Department[]>("/api/departments");
      setAllDepartments(data);
    } catch {
      setAllDepartments([]);
    }
  }, []);

  // Initial load
  useEffect(() => {
    loadAllDepartments();
    api<Department[]>("/api/knowledge-types").then(setTypes).catch(() => {});
  }, [loadAllDepartments]);

  // Load skills when filters change (debounced search)
  useEffect(() => {
    const timer = setTimeout(() => {
      loadSkills();
    }, 200);

    return () => clearTimeout(timer);
  }, [loadSkills]);

  useEffect(() => {
    const processingIds = skills
      .filter(s => s.status === "processing" || s.status === "deleting")
      .map(s => s.id);

    if (processingIds.length === 0) return;

    const interval = setInterval(() => {
      const params = new URLSearchParams();
      processingIds.forEach(id => params.append("ids", id));
      params.set("limit", "2000"); // Ensure all processing items are returned

      api<SkillListResponse>(`/api/skills?${params.toString()}`)
        .then(data => {
          setSkills(prev => {
            // IDs được trả về từ API (còn tồn tại trong DB)
            const returnedIds = new Set(data.items.map(i => i.id));

            // IDs đang poll nhưng không có trong response → đã bị xóa khỏi DB
            const deletedIds = new Set(processingIds.filter(id => !returnedIds.has(id)));

            // Bắt đầu bằng cách loại bỏ các skill đã xóa
            let updatedItems = deletedIds.size > 0
              ? prev.filter(s => !deletedIds.has(s.id))
              : [...prev];
            let hasChanges = deletedIds.size > 0;

            // Cập nhật skill có trạng thái mới (processing → active, etc.)
            data.items.forEach(newItem => {
              const idx = updatedItems.findIndex(s => s.id === newItem.id);
              if (idx !== -1 && JSON.stringify(updatedItems[idx]) !== JSON.stringify(newItem)) {
                updatedItems[idx] = newItem;
                hasChanges = true;
              }
            });

            // Đồng bộ total khi có skill bị xóa khỏi state
            if (deletedIds.size > 0) {
              setTotal(prev => Math.max(0, prev - deletedIds.size));
            }

            return hasChanges ? updatedItems : prev;
          });
        })
        .catch(err => console.error("Polling error:", err));
    }, 3000);

    return () => clearInterval(interval);
  }, [skills.map(s => s.status).join(",")]);



  const handleDelete = async (id: string, name: string) => {
    if (!confirm(t("Are you sure you want to delete Skill \"{name}\"?", { name }))) return;
    try {
      await api(`/api/skills/${id}`, { method: "DELETE" });
      loadSkills();
    } catch (error) {
      alert(t("Delete failed: {error}", { error: error instanceof Error ? error.message : t("Unknown error") }));
    }
  };

  const handleSubmitContribution = async () => {
    if (!activeContributionId) return;
    if (!confirm(t("Are you sure you want to submit this contribution for review?"))) return;

    try {
      await api(`/api/skill-contributions/${activeContributionId}/submit`, { method: "POST" });
      alert(t("Contribution submitted successfully!"));
      setActiveContributionId(null);
      loadSkills();
    } catch (err) {
      console.error("Failed to submit contribution:", err);
      alert(t("Submit failed: {error}", { error: err instanceof Error ? err.message : t("Unknown error") }));
    }
  };

  const handleSearch = (q: string) => {
    setSearch(q);
  };





  const handleApproved = () => {
    alert(t("Contribution approved and merged successfully!"));
    setPendingContributions(prev => prev.filter(c => c.id !== approving?.id));
    setApproving(null);
    setReviewContributionId(null);
    loadSkills();
  };

  const handleReject = async (id: string) => {
    if (!confirm(t("Are you sure you want to REJECT this contribution?"))) return;
    try {
      await api(`/api/skill-contributions/${id}/reject`, { method: "POST" });
      alert(t("Contribution rejected."));
      setReviewContributionId(null);
      // Remove from local state immediately for instant feedback
      setPendingContributions(prev => prev.filter(c => c.id !== id));
      loadSkills();
    } catch (err) {
      alert(t("Rejection failed: {error}", { error: err instanceof Error ? err.message : t("Unknown error") }));
      setReviewContributionId(null);
      setPendingContributions(prev => prev.filter(c => c.id !== id));
    }
  };

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={t("AI Skill Library")}
        description={t("Manage and deploy skill packages for your AI system.")}
        action={
          <div className="flex items-center gap-3">
            {canCreate && (
              <ContributeDialog
                onContributionCreated={(id) => setActiveContributionId(id)}
                trigger={
                  <Button variant="outline" className="gap-2 border-primary/20 hover:bg-primary/5 text-primary">
                    <span className="material-symbols-outlined text-sm">edit_square</span>
                    {t("Propose New Skill")}
                  </Button>
                }
              />
            )}
            {canCreate && (
              <UploadSkillDialog
                onUploaded={() => loadSkills()}
              />
            )}
          </div>
        }
      />

      <div className="grid grid-cols-1 lg:grid-cols-4 gap-6">
        <div className="lg:col-span-1 flex flex-col gap-4">
          <SkillSidebarFilters
            departments={allDepartments}
            selectedDepartment={selectedDepartment}
            onSelectDepartment={setSelectedDepartment}
            types={types}
            selectedType={selectedType}
            onSelectType={setSelectedType}
          />

          <PendingContributionsSidebar
            onReview={setReviewContributionId}
            contributions={pendingContributions}
            onDataUpdate={setPendingContributions}
            refreshInterval={15000}
          />
        </div>

        {/* Main Content Area */}
        <div
          ref={scrollContainerRef}
          className="lg:col-span-3 flex flex-col gap-2"
        >
          <MyContributions
            key={activeContributionId || "list"}
            onEdit={setActiveContributionId}
            onRefreshNeeded={loadSkills}
            departments={allDepartments}
            refreshInterval={15000}
          />

          <div className="bg-background/40 rounded-2xl border border-border/50 p-6">
            <div className="flex flex-col gap-4">
              {loading && skills.length === 0 ? (
                <div className="flex items-center justify-center py-24">
                  <span className="material-symbols-outlined text-3xl text-muted-foreground animate-spin">progress_activity</span>
                </div>
              ) : (
                <SkillTable
                  skills={skills}
                  loading={loading}
                  onDelete={handleDelete}
                  onRefresh={loadSkills}
                  onClick={(slug) => router.push(`/skills/${slug}`)}
                  onSearch={handleSearch}
                  total={total}
                  search={search}
                />
              )}
            </div>
          </div>
        </div>
      </div>

      {activeContributionId && (
        <Dialog open onOpenChange={() => setActiveContributionId(null)}>
          <DialogContent showCloseButton={false} className="!max-w-[98vw] w-[1800px] h-[96vh] p-0 gap-0 overflow-hidden rounded-xl border border-border shadow-2xl flex flex-col fixed top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2">
            <DialogHeader className="p-4 border-b border-border shrink-0 bg-primary/5">
              <div className="flex items-center justify-between pr-8">
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded-xl bg-primary/10 flex items-center justify-center">
                    <span className="material-symbols-outlined text-primary">edit_note</span>
                  </div>
                  <div>
                    <DialogTitle className="text-xl font-serif">{t("Editing Contribution")}</DialogTitle>
                    <p className="text-xs text-muted-foreground font-manrope">{t("Draft Mode")}</p>
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    id="force-submit-button"
                    onClick={handleSubmitContribution}
                    className="h-8 px-4 flex items-center justify-center bg-primary text-primary-foreground rounded-lg font-bold text-xs uppercase tracking-wider hover:opacity-90 shadow-lg transition-all"
                  >
                    {t("Contribute")}
                  </button>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={async () => {
                      if (!confirm(t("Are you sure you want to delete this draft contribution? This action cannot be undone."))) return;
                      try {
                        const { api } = await import("@/lib/api");
                        await api(`/api/skill-contributions/${activeContributionId}`, { method: "DELETE" });
                        setActiveContributionId(null);
                        loadSkills();
                      } catch (err) {
                        console.error("Failed to delete contribution:", err);
                        alert(t("Delete failed: {error}", { error: err instanceof Error ? err.message : t("Unknown error") }));
                      }
                    }}
                    className="h-8 w-8 text-muted-foreground hover:bg-destructive/10 hover:text-destructive transition-all"
                    title={t("Delete Draft")}
                  >
                    <span className="material-symbols-outlined text-lg">delete</span>
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => setActiveContributionId(null)}
                    className="h-8 w-8 hover:bg-muted transition-all"
                    title={t("Close Editor")}
                  >
                    <span className="material-symbols-outlined text-lg">close</span>
                  </Button>
                </div>
              </div>
            </DialogHeader>
            <div className="flex-1 overflow-hidden">
              <SkillEditor
                contributionId={activeContributionId}
                mode="edit"
              />
            </div>
          </DialogContent>
        </Dialog>
      )}

      {approving && (
        <ApproveContributionDialog
          contribution={approving}
          onClose={() => setApproving(null)}
          onApproved={handleApproved}
        />
      )}

      {reviewContributionId && (
        <Dialog open onOpenChange={() => setReviewContributionId(null)}>
          <DialogContent showCloseButton={false} className="!max-w-[98vw] w-[1800px] h-[96vh] p-0 gap-0 overflow-hidden rounded-xl border border-border shadow-2xl flex flex-col fixed top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2">
            <DialogHeader className="p-4 border-b border-border shrink-0 bg-primary/5">
              <div className="flex items-center justify-between pr-8">
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded-xl bg-primary/10 flex items-center justify-center">
                    <span className="material-symbols-outlined text-primary">rate_review</span>
                  </div>
                  <div>
                    <DialogTitle className="text-xl font-serif">{t("Review Contribution")}</DialogTitle>
                    <p className="text-xs text-muted-foreground font-manrope">
                      {rich("Submitted by {name}", {
                        name: <span className="font-bold text-foreground">{pendingContributions.find(c => c.id === reviewContributionId)?.contributor_name}</span>,
                      })}
                    </p>
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => handleReject(reviewContributionId)}
                    className="h-8 gap-2 text-muted-foreground hover:bg-destructive/10 hover:text-destructive transition-all"
                  >
                    <span className="material-symbols-outlined text-sm">close</span>
                    {t("Reject")}
                  </Button>
                  <Button
                    variant="default"
                    size="sm"
                    onClick={() => setApproving(pendingContributions.find((c) => c.id === reviewContributionId) ?? null)}
                    className="h-8 gap-2 bg-primary text-primary-foreground hover:opacity-90 shadow-lg transition-all font-bold"
                  >
                    <span className="material-symbols-outlined text-sm">check_circle</span>
                    {t("Approve & Merge")}
                  </Button>
                  <div className="w-px h-6 bg-border mx-1" />
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => setReviewContributionId(null)}
                    className="h-8 w-8 hover:bg-muted transition-all"
                    title={t("Close Reviewer")}
                  >
                    <span className="material-symbols-outlined text-lg">close</span>
                  </Button>
                </div>
              </div>
            </DialogHeader>
            <div className="flex-1 overflow-hidden">
              <SkillEditor
                contributionId={reviewContributionId}
                mode="review"
                onStatusChange={() => {
                  setReviewContributionId(null);
                  loadSkills();
                }}
              />
            </div>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
