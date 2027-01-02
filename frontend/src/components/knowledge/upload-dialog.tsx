"use client";

import { memo, useEffect, useEffectEvent, useRef, useState } from "react";
import { documentUploads, useDocumentUploads } from "@/lib/document-uploads";
import {
  ACCEPTED_EXTENSIONS,
  needsKnowledgeType,
  validateFile,
  type UploadItem,
} from "@/lib/upload-queue";
import { msg } from "@/lib/i18n/dictionary";
import { useI18n, type I18n } from "@/lib/i18n/provider";
import { PlacementFields } from "@/components/knowledge/placement-fields";
import { documentDepartments, documentTypes } from "@/lib/access";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

type KnowledgeType = {
  id: string;
  slug: string;
  name: string;
  color: string;
};

type Department = {
  id: string;
  name: string;
};

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  types: KnowledgeType[];
  departments: Department[];
  onUploaded: () => void;
};

const ACCEPT_STRING = ACCEPTED_EXTENSIONS.map((e) => `.${e}`).join(",");

function formatFileSize(bytes: number, formatNumber: I18n["formatNumber"]): string {
  const oneDecimal = (value: number) =>
    formatNumber(value, { minimumFractionDigits: 1, maximumFractionDigits: 1, useGrouping: false });
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${oneDecimal(bytes / 1024)} KB`;
  return `${oneDecimal(bytes / (1024 * 1024))} MB`;
}

const STATUS_VIEW = {
  queued: { icon: "schedule", label: msg("Waiting"), className: "text-muted-foreground" },
  uploading: { icon: "progress_activity", label: msg("Uploading"), className: "text-primary" },
  done: { icon: "check_circle", label: msg("Uploaded"), className: "text-green-600 dark:text-green-400" },
  failed: { icon: "error", label: msg("Failed"), className: "text-destructive" },
} as const;

/** Memoized, so a progress update redraws one row and not the whole list. */
const UploadRow = memo(function UploadRow({ item, removable }: { item: UploadItem; removable: boolean }) {
  const { t, serverText, formatNumber } = useI18n();
  const { file, status, error } = item;
  const view = STATUS_VIEW[status];
  return (
    <li className="flex items-start gap-2 px-3 py-2 [content-visibility:auto] [contain-intrinsic-size:auto_3rem]">
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium text-foreground truncate" title={file.name}>{file.name}</p>
        <p className="text-xs text-muted-foreground">{formatFileSize(file.size, formatNumber)}</p>
        {error && <p className="text-xs text-destructive break-words">{serverText(error)}</p>}
      </div>
      <span className={`flex items-center gap-1 text-xs shrink-0 ${view.className}`}>
        <span
          aria-hidden="true"
          className={`material-symbols-outlined ${status === "uploading" ? "animate-spin" : ""}`}
          style={{ fontSize: 14 }}
        >
          {view.icon}
        </span>
        {t(view.label)}
      </span>
      {removable && (
        <button
          type="button"
          aria-label={t("Remove {name}", { name: file.name })}
          onClick={() => documentUploads.remove(item.id)}
          className="rounded-md hover:bg-accent/50 text-muted-foreground hover:text-foreground transition-colors shrink-0"
        >
          <span aria-hidden="true" className="material-symbols-outlined" style={{ fontSize: 16 }}>close</span>
        </button>
      )}
    </li>
  );
});

export function UploadDialog({ open, onOpenChange, types, departments, onUploaded }: Props) {
  const { t, serverText } = useI18n();
  const { user, isAdmin, canManage, refresh } = useAuth();
  const { items, running, stopping, settings: saved, uploadedCount } = useDocumentUploads();
  // A batch survives leaving this page, so start from the settings it was sent with
  const [pickedType, setTypeId] = useState(saved?.typeId ?? "");
  const [pickedDepts, setSelectedDepts] = useState<string[]>(saved?.departmentIds ?? []);
  const [keepVerbatim, setKeepVerbatim] = useState(saved?.keepVerbatim ?? false);
  const [rejected, setRejected] = useState<string[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const done = items.filter((i) => i.status === "done").length;
  const failed = items.filter((i) => i.status === "failed").length;
  // Rights can change while a batch waits, so drop what is no longer allowed.
  // An empty list has not been loaded yet.
  const typeId = !user || types.length === 0 || documentTypes(user, types).some((x) => x.id === pickedType)
    ? pickedType : "";
  const allowedDepts = user ? documentDepartments(user, departments, typeId || undefined) : [];
  const selectedDepts = departments.length === 0
    ? pickedDepts : pickedDepts.filter((id) => allowedDepts.some((d) => d.id === id));
  const placeMissing = !isAdmin && (!typeId || selectedDepts.length === 0);
  const started = running || done + failed > 0;
  // Once a document exists, the rest of the batch must be filed the same way
  const locked = running || (done > 0 && !placeMissing);
  const typeMissing = needsKnowledgeType(items.length, typeId);

  const typePlaceholder = items.length > 1
    ? t("Select type (required for multiple files)")
    : isAdmin ? t("Select type (optional)") : t("Select type");

  const remaining = items.length - done;
  let uploadLabel = t("Upload");
  if (done + failed > 0) {
    uploadLabel = remaining === 1
      ? t("Retry {n} file", { n: remaining })
      : t("Retry {n} files", { n: remaining });
  } else if (items.length > 1) uploadLabel = t("Upload {n} files", { n: items.length });

  const notifyUploaded = useEffectEvent(() => onUploaded());
  useEffect(() => {
    if (uploadedCount > 0) notifyUploaded();
  }, [uploadedCount]);

  const handleFiles = (files: File[]) => {
    if (running || files.length === 0) return;
    const problems: string[] = [];
    const valid = files.filter((f) => {
      const problem = validateFile(f);
      if (problem) problems.push(`${f.name}: ${serverText(problem)}`);
      return !problem;
    });
    const duplicates = documentUploads.add(valid);
    setRejected([...problems, ...duplicates.map((name) => t("{name}: already in the list", { name }))]);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setDragOver(false);
    handleFiles(Array.from(e.dataTransfer.files));
  };

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setDragOver(!running);
  };

  const handleDragLeave = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setDragOver(false);
  };

  const handleUpload = async () => {
    setRejected([]);
    const allDone = await documentUploads.start({
      typeId, departmentIds: selectedDepts, keepVerbatim,
    });
    if (!allDone) {
      void refresh(); // the list shows what failed, and a changed right can be the reason
      return;
    }
    onOpenChange(false);
    setTypeId("");
    setSelectedDepts([]);
    setKeepVerbatim(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="text-xl font-heading">{t("Upload Document")}</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-4 mt-2 min-w-0">
          {/* Drag & drop zone */}
          <div className="flex flex-col gap-2 min-w-0">
            <Label>{t("Files")}</Label>
            <div
              onDrop={handleDrop}
              onDragOver={handleDragOver}
              onDragLeave={handleDragLeave}
              onClick={() => { if (!running) fileInputRef.current?.click(); }}
              className={`
                relative flex flex-col items-center justify-center gap-2 px-4 py-6
                rounded-xl border-2 border-dashed transition-all duration-200 overflow-hidden
                ${running ? "cursor-not-allowed opacity-50" : "cursor-pointer"}
                ${dragOver
                  ? "border-primary bg-primary/5 scale-[1.01]"
                  : "border-border hover:border-primary/40 hover:bg-accent/30"
                }
              `}
            >
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept={ACCEPT_STRING}
                onChange={(e) => {
                  // Copy first: clearing the value, so that the same file can be
                  // picked again, also empties this live list
                  const files = Array.from(e.target.files ?? []);
                  e.target.value = "";
                  handleFiles(files);
                }}
                className="hidden"
              />

              <div className={`w-10 h-10 rounded-full flex items-center justify-center transition-colors ${
                dragOver ? "bg-primary/15" : "bg-accent/60"
              }`}>
                <span className={`material-symbols-outlined transition-colors ${
                  dragOver ? "text-primary" : "text-muted-foreground"
                }`} style={{ fontSize: 22 }}>
                  upload_file
                </span>
              </div>
              <div className="text-center">
                <p className="text-sm text-foreground font-medium">
                  {dragOver ? t("Drop files here") : t("Drag & drop or click to browse")}
                </p>
                <p className="text-xs text-muted-foreground mt-0.5">
                  {t("PDF, DOCX, XLSX, CSV, TXT, MD, PPTX · Max 50 MB each")}
                </p>
              </div>
            </div>

            {items.length > 0 && (
              <ul className="border rounded-lg divide-y max-h-60 overflow-y-auto bg-background" aria-label={t("Selected files")}>
                {items.map((item) => (
                  <UploadRow key={item.id} item={item} removable={!running && item.status !== "done"} />
                ))}
              </ul>
            )}

            {started && (
              <div className="flex flex-col gap-1">
                <progress
                  className="w-full h-2 appearance-none rounded-full overflow-hidden bg-muted [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary [&::-moz-progress-bar]:bg-primary"
                  aria-label={t("Upload progress")}
                  max={items.length}
                  value={done + failed}
                />
                <p aria-live="polite" className="text-xs text-muted-foreground">
                  {t("{done} of {total} uploaded, {failed} failed", { done, total: items.length, failed })}
                </p>
              </div>
            )}

            {rejected.length > 0 && (
              <div
                role="alert"
                className="text-destructive text-xs bg-destructive/10 px-3 py-2 rounded-lg max-h-32 overflow-y-auto"
              >
                <p className="font-medium">{t("Not added:")}</p>
                <ul>
                  {rejected.map((message, index) => (
                    <li key={index} className="break-words">{message}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          <PlacementFields
            types={types}
            departments={departments}
            typeId={typeId}
            departmentIds={selectedDepts}
            onTypeChange={setTypeId}
            onDepartmentsChange={setSelectedDepts}
            typePlaceholder={typePlaceholder}
            disabled={locked}
          >
            {typeMissing && (
              <p className="text-xs text-amber-600 dark:text-amber-400">
                {t("Files uploaded together share one Knowledge Type. Select it to continue.")}
              </p>
            )}

            {/* Verbatim mode — skip wiki, keep original exact */}
            <div className="flex flex-col gap-1.5">
              <label className="flex items-start gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={keepVerbatim}
                  disabled={locked}
                  onChange={(e) => setKeepVerbatim(e.target.checked)}
                  className="rounded border-border mt-0.5"
                />
                <span className="text-sm font-medium text-foreground">
                  {t("Keep verbatim — skip wiki generation")}
                </span>
              </label>
              <p className="text-xs text-muted-foreground ml-6">
                {t("Use for official or high-fidelity documents (contracts, decrees, regulations). The document is stored and searched exactly as-is, skipping AI summarization or rewriting.")}
              </p>
            </div>
          </PlacementFields>

          {!canManage && (
            <p className="rounded-lg bg-secondary/50 px-3 py-2 text-xs">
              {t("A knowledge manager of the department checks your document first. Until the approval only you and the people who can approve it see it.")}
            </p>
          )}

          {running && (
            <p className="text-xs text-muted-foreground">
              {t("Uploads continue if you close this window. Keep this browser tab open.")}
            </p>
          )}

          <div className="flex flex-wrap justify-end gap-2 mt-2">
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {running ? t("Close") : t("Cancel")}
            </Button>
            {items.length > 1 && (running ? (
              <Button variant="outline" disabled={stopping} onClick={() => documentUploads.stop()}>
                {stopping ? t("Stopping...") : t("Stop")}
              </Button>
            ) : (
              <Button
                variant="outline"
                onClick={() => {
                  documentUploads.reset();
                  setRejected([]);
                }}
              >
                {t("Clear list")}
              </Button>
            ))}
            <Button
              disabled={items.length === 0 || running || typeMissing || placeMissing}
              onClick={handleUpload}
              className="bg-primary text-primary-foreground hover:bg-primary/90"
            >
              {running ? (
                <span className="flex items-center gap-2">
                  <span className="material-symbols-outlined animate-spin text-sm">
                    progress_activity
                  </span>
                  {t("Uploading...")}
                </span>
              ) : (
                uploadLabel
              )}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
