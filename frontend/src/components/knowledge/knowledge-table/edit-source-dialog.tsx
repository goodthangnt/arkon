import React from "react";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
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

  // Departments decide where wiki pages get committed; the worker
  // reads them at commit time. Allowing edits mid-pipeline could land pages
  // in the wrong scope (visibility leak). Backend enforces this too — UI just
  // makes it obvious so users don't get a 409 on save.
  const inFlight = ["pending", "processing", "awaiting_approval", "plan_ready"].includes(
    source.status,
  );

  const toggleDept = (deptId: string) => {
    setSelectedDepts((prev) =>
      prev.includes(deptId) ? prev.filter((d) => d !== deptId) : [...prev, deptId]
    );
  };

  const deptChanged = () => {
    const orig = new Set(originalDepts.current);
    const cur = new Set(selectedDepts);
    return orig.size !== cur.size || selectedDepts.some((d) => !orig.has(d));
  };

  const doSave = async () => {
    setSaving(true);
    setError("");
    setPendingConfirm(false);
    try {
      // While in-flight, only send cosmetic fields. Backend rejects any
      // department payload in those statuses, even if the value is unchanged.
      const body: Record<string, unknown> = {
        title: title || undefined,
        knowledge_type_id: typeId || null,
      };
      if (!inFlight) {
        body.department_ids = selectedDepts;
      }
      await api(`/api/sources/${source.id}`, { method: "PATCH", body });
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to save"));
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
      <DialogContent className="sm:max-w-md">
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

          <div className="flex flex-col gap-1.5">
            <Label>{t("Knowledge Type")}</Label>
            <Select value={typeId} onValueChange={(v) => setTypeId(v ?? "")}>
              <SelectTrigger className="bg-background">
                {typeId ? (() => { const type = types.find(x => x.id === typeId); return type ? (
                  <div className="flex items-center gap-2">
                    <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: type.color }} />
                    <span>{type.name}</span>
                  </div>
                ) : <SelectValue placeholder={t("No type")} />; })() : <SelectValue placeholder={t("No type")} />}
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="">{t("No type")}</SelectItem>
                {types.map((type) => (
                  <SelectItem key={type.id} value={type.id}>
                    <div className="flex items-center gap-2">
                      <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: type.color }} />
                      {type.name}
                    </div>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {inFlight && (
            <div className="rounded-lg border border-amber-300 bg-amber-50 dark:border-amber-700 dark:bg-amber-950/30 px-3 py-2 text-xs text-amber-800 dark:text-amber-300 flex items-start gap-1.5">
              <span className="material-symbols-outlined shrink-0" style={{ fontSize: 14, marginTop: 1 }}>info</span>
              <span>
                {rich("This document is being processed. You can change its {title} and {type}, but its {departments} can only be changed after processing finishes or fails, so that wiki pages are not saved in the wrong scope.", {
                  title: <strong>{t("title||field in a sentence")}</strong>,
                  type: <strong>{t("knowledge type||field in a sentence")}</strong>,
                  departments: <strong>{t("departments||field in a sentence")}</strong>,
                })}
              </span>
            </div>
          )}

          {/* Multi-department selection */}
          <div className="flex flex-col gap-1.5">
            <Label className={inFlight ? "text-muted-foreground" : ""}>{t("Departments")}</Label>
            <p className="text-xs text-muted-foreground">
              {t("Select which departments can access this document. Leave empty for global access.")}
            </p>
            <div className={`border rounded-lg p-2 max-h-40 overflow-y-auto bg-background ${inFlight ? "opacity-60" : ""}`}>
              {departments.length === 0 ? (
                <span className="text-xs text-muted-foreground">{t("No departments available")}</span>
              ) : (
                departments.map((d) => (
                  <label
                    key={d.id}
                    className={`flex items-center gap-2 px-2 py-1.5 rounded hover:bg-muted ${inFlight ? "cursor-not-allowed" : "cursor-pointer"}`}
                  >
                    <input
                      type="checkbox"
                      checked={selectedDepts.includes(d.id)}
                      onChange={() => toggleDept(d.id)}
                      disabled={inFlight}
                      className="rounded border-border"
                    />
                    <span className="text-sm">{d.name}</span>
                  </label>
                ))
              )}
            </div>
            {selectedDepts.length > 0 && (
              <div className="flex flex-wrap gap-1 mt-1">
                {selectedDepts.map((id) => {
                  const name = departments.find((d) => d.id === id)?.name ?? id;
                  return (
                    <span
                      key={id}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium bg-primary/10 text-primary"
                    >
                      {name}
                      <button
                        type="button"
                        onClick={() => toggleDept(id)}
                        className="hover:text-destructive"
                      >
                        ×
                      </button>
                    </span>
                  );
                })}
              </div>
            )}
            {selectedDepts.length === 0 && (
              <p className="text-xs text-amber-600 dark:text-amber-400 flex items-start gap-1.5 mt-0.5">
                <span className="material-symbols-outlined shrink-0" style={{ fontSize: 13, marginTop: 1 }}>warning</span>
                {t("No department selected: all employees will be able to read this content. Select a department if it is sensitive.")}
              </p>
            )}
          </div>

          {pendingConfirm && (
            <div className="rounded-lg border border-amber-300 bg-amber-50 dark:border-amber-700 dark:bg-amber-950/30 p-3 flex flex-col gap-3">
              <p className="text-sm text-amber-800 dark:text-amber-300">
                {t("Changing the departments moves the wiki pages of this document to the new departments. The pages cannot be viewed during the move. Continue?")}
              </p>
              <div className="flex justify-end gap-2">
                <Button variant="outline" size="sm" onClick={() => setPendingConfirm(false)}>{t("Cancel")}</Button>
                <Button size="sm" onClick={doSave} className="bg-amber-600 hover:bg-amber-700 text-white">
                  {t("Confirm")}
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
              disabled={saving || pendingConfirm}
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
