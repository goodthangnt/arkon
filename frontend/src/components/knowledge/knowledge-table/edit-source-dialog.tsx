import Link from "next/link";
import React from "react";
import { PlacementFields } from "@/components/knowledge/placement-fields";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useI18n } from "@/lib/i18n/provider";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Source, KnowledgeType, Department } from "./types";

export function EditSourceDialog({
  source,
  types,
  departments,
  onClose,
  onSaved,
}: {
  source: Source;
  types: KnowledgeType[];
  departments: Department[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t, rich } = useI18n();
  const { isAdmin } = useAuth();
  const [title, setTitle] = React.useState(source.title);
  const [typeId, setTypeId] = React.useState(source.knowledge_type_id || "");
  const [selectedDepts, setSelectedDepts] = React.useState<string[]>(source.department_ids || []);
  const originalDepts = React.useRef<string[]>(source.department_ids || []);

  React.useEffect(() => {
    setSelectedDepts(source.department_ids || []);
    originalDepts.current = source.department_ids || [];
  }, [source.id]);
  const [saving, setSaving] = React.useState(false);
  const [error, setError] = React.useState("");
  const [pendingConfirm, setPendingConfirm] = React.useState(false);
  // Wiki pages that keep text of this document after it has moved
  const [sharedPages, setSharedPages] = React.useState<{ slug: string; title: string }[]>([]);

  // The worker reads departments and type while it runs, so a change now could
  // write pages where people without the right can read them. The server refuses it.
  const inFlight = ["pending", "processing", "awaiting_approval", "plan_ready"].includes(
    source.status,
  );

  const deptChanged = () => {
    const orig = new Set(originalDepts.current);
    const cur = new Set(selectedDepts);
    return orig.size !== cur.size || selectedDepts.some((d) => !orig.has(d));
  };

  const doSave = async (acceptSharedPages = false) => {
    setSaving(true);
    setError("");
    setPendingConfirm(false);
    setSharedPages([]);
    try {
      await api(`/api/sources/${source.id}`, {
        method: "PATCH",
        body: {
          title: title || undefined,
          // Only what was changed: the list can lack departments that this person may not know about
          ...(!inFlight && typeId !== (source.knowledge_type_id || "") && { knowledge_type_id: typeId || null }),
          ...(!inFlight && deptChanged() && { department_ids: selectedDepts }),
          accept_shared_pages: acceptSharedPages,
        },
      });
      onSaved();
    } catch (err) {
      const pages = err instanceof ApiError
        ? (err.data as { detail?: { pages?: { slug: string; title: string }[] } } | null)?.detail?.pages
        : undefined;
      if (pages?.length) setSharedPages(pages);
      else setError(err instanceof Error ? err.message : t("Failed to save"));
    } finally {
      setSaving(false);
    }
  };

  const handleSave = () => {
    if (source.status === "ready" && deptChanged()) {
      setPendingConfirm(true);
    } else {
      doSave();
    }
  };

  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="sm:max-w-md max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="text-xl">{t("Edit Document")}</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-4 mt-2">
          <div className="flex flex-col gap-1.5">
            <Label>{t("Title")}</Label>
            <Input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className="bg-background"
            />
          </div>

          {source.status === "rejected" && source.error_message && (
            <div className="rounded-lg bg-destructive/10 px-3 py-2 text-sm">
              <p className="font-medium text-destructive">{t("Reason of the refusal")}</p>
              <p className="whitespace-pre-wrap break-words">{source.error_message}</p>
            </div>
          )}

          {inFlight && (
            <div className="rounded-lg border border-amber-300 bg-amber-50 dark:border-amber-700 dark:bg-amber-950/30 px-3 py-2 text-xs text-amber-800 dark:text-amber-300 flex items-start gap-1.5">
              <span className="material-symbols-outlined shrink-0" style={{ fontSize: 14, marginTop: 1 }}>info</span>
              <span>
                {rich("This document is being processed. You can change its {title}, but its {type} and {departments} can only be changed after processing finishes or fails, so that no wiki page becomes visible to the wrong people.", {
                  title: <strong>{t("title||field in a sentence")}</strong>,
                  type: <strong>{t("knowledge type||field in a sentence")}</strong>,
                  departments: <strong>{t("departments||field in a sentence")}</strong>,
                })}
              </span>
            </div>
          )}

          <PlacementFields
            types={types}
            departments={departments}
            typeId={typeId}
            departmentIds={selectedDepts}
            onTypeChange={(id) => { setTypeId(id); setSharedPages([]); }}
            onDepartmentsChange={(ids) => { setSelectedDepts(ids); setSharedPages([]); }}
            typePlaceholder={t("No type")}
            typeRequired={!!source.knowledge_type_id}
            disabled={inFlight}
          />

          {pendingConfirm && (
            <div className="rounded-lg border border-amber-300 bg-amber-50 dark:border-amber-700 dark:bg-amber-950/30 p-3 flex flex-col gap-3">
              <p className="text-sm text-amber-800 dark:text-amber-300">
                {t("Changing the departments moves the wiki pages of this document to the new departments. The pages cannot be viewed during the move. Continue?")}
              </p>
              <div className="flex justify-end gap-2">
                <Button variant="outline" size="sm" onClick={() => setPendingConfirm(false)}>{t("Cancel")}</Button>
                <Button size="sm" onClick={() => doSave()} className="bg-amber-600 hover:bg-amber-700 text-white">
                  {t("Confirm")}
                </Button>
              </div>
            </div>
          )}

          {sharedPages.length > 0 && (
            <div role="alert" className="rounded-lg border border-amber-300 bg-amber-50 dark:border-amber-700 dark:bg-amber-950/30 p-3 flex flex-col gap-3 text-sm text-amber-800 dark:text-amber-300">
              <p>
                {t("Text of this document is also in wiki pages that it shares with other documents. These pages stay in the old department, and people there can still read the text:")}
              </p>
              <ul className="list-disc pl-5 max-h-40 overflow-y-auto">
                {sharedPages.map((page) => (
                  <li key={page.slug}>
                    <Link href={`/wiki/${page.slug}`} target="_blank" className="underline">{page.title}</Link>
                  </li>
                ))}
              </ul>
              <div className="flex justify-end gap-2">
                <Button variant="outline" size="sm" onClick={() => setSharedPages([])}>{t("Cancel")}</Button>
                <Button size="sm" onClick={() => doSave(true)} className="bg-amber-600 hover:bg-amber-700 text-white">
                  {t("Move anyway")}
                </Button>
              </div>
            </div>
          )}

          {error && (
            <p className="text-destructive text-sm bg-destructive/10 px-3 py-2 rounded-lg">
              {error}
            </p>
          )}

          <div className="flex justify-end gap-2 mt-2">
            <Button variant="outline" onClick={onClose}>{t("Cancel")}</Button>
            <Button
              disabled={saving || pendingConfirm || sharedPages.length > 0 || (!isAdmin && (!typeId || selectedDepts.length === 0))}
              onClick={handleSave}
              className="bg-primary text-primary-foreground hover:bg-primary/90"
            >
              {saving ? (
               <span className="flex items-center gap-2">
                 <span className="material-symbols-outlined animate-spin text-sm">progress_activity</span>
                 {t("Saving...")}
               </span>
              ) : t("Save")}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
