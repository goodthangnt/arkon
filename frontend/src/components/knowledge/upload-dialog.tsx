"use client";

import { memo, useEffect, useEffectEvent, useRef, useState } from "react";
import { api } from "@/lib/api";
import { documentUploads, useDocumentUploads } from "@/lib/document-uploads";
import {
  ACCEPTED_EXTENSIONS,
  needsKnowledgeType,
  validateFile,
  type UploadItem,
} from "@/lib/upload-queue";
import { Button } from "@/components/ui/button";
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

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const STATUS_VIEW = {
  queued: { icon: "schedule", label: "Waiting", className: "text-muted-foreground" },
  uploading: { icon: "progress_activity", label: "Uploading", className: "text-primary" },
  done: { icon: "check_circle", label: "Uploaded", className: "text-green-600 dark:text-green-400" },
  failed: { icon: "error", label: "Failed", className: "text-destructive" },
} as const;

/** Memoized, so a progress update redraws one row and not the whole list. */
const UploadRow = memo(function UploadRow({ item, removable }: { item: UploadItem; removable: boolean }) {
  const { file, status, error } = item;
  const view = STATUS_VIEW[status];
  return (
    <li className="flex items-start gap-2 px-3 py-2 [content-visibility:auto] [contain-intrinsic-size:auto_3rem]">
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium text-foreground truncate" title={file.name}>{file.name}</p>
        <p className="text-xs text-muted-foreground">{formatFileSize(file.size)}</p>
        {error && <p className="text-xs text-destructive break-words">{error}</p>}
      </div>
      <span className={`flex items-center gap-1 text-xs shrink-0 ${view.className}`}>
        <span
          aria-hidden="true"
          className={`material-symbols-outlined ${status === "uploading" ? "animate-spin" : ""}`}
          style={{ fontSize: 14 }}
        >
          {view.icon}
        </span>
        {view.label}
      </span>
      {removable && (
        <button
          type="button"
          aria-label={"Remove " + file.name}
          onClick={() => documentUploads.remove(item.id)}
          className="rounded-md hover:bg-accent/50 text-muted-foreground hover:text-foreground transition-colors shrink-0"
        >
          <span aria-hidden="true" className="material-symbols-outlined" style={{ fontSize: 16 }}>close</span>
        </button>
      )}
    </li>
  );
});

const fileCount = (n: number) => `${n} ${n === 1 ? "file" : "files"}`;

export function UploadDialog({ open, onOpenChange, types, departments, onUploaded }: Props) {
  const { items, running, stopping, settings: saved, uploadedCount } = useDocumentUploads();
  // A batch survives leaving this page, so start from the settings it was sent with
  const [typeId, setTypeId] = useState(saved?.typeId ?? "");
  const [selectedDepts, setSelectedDepts] = useState<string[]>(saved?.departmentIds ?? []);
  const [scopeType, setScopeType] = useState(saved?.scopeType ?? "global");
  const [scopeId, setScopeId] = useState(saved?.scopeId ?? "");
  const [keepVerbatim, setKeepVerbatim] = useState(saved?.keepVerbatim ?? false);
  const [projects, setProjects] = useState<{ id: string; name: string }[]>([]);
  const [rejected, setRejected] = useState<string[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const done = items.filter((i) => i.status === "done").length;
  const failed = items.filter((i) => i.status === "failed").length;
  const started = running || done + failed > 0;
  // Once a document exists, the rest of the batch must be filed the same way
  const locked = running || done > 0;
  const typeMissing = needsKnowledgeType(items.length, typeId);

  const typePlaceholder = items.length > 1
    ? "Select type (required for multiple files)"
    : "Select type (optional)";

  let uploadLabel = "Upload";
  if (done + failed > 0) uploadLabel = `Retry ${fileCount(items.length - done)}`;
  else if (items.length > 1) uploadLabel = `Upload ${fileCount(items.length)}`;

  const toggleDept = (deptId: string) => {
    setSelectedDepts((prev) =>
      prev.includes(deptId) ? prev.filter((d) => d !== deptId) : [...prev, deptId]
    );
  };

  useEffect(() => {
    if (!open) return;
    api<{ id: string; name: string }[]>("/api/projects")
      .then((data) => setProjects(Array.isArray(data) ? data : []))
      .catch(() => setProjects([]));
  }, [open]);

  const notifyUploaded = useEffectEvent(() => onUploaded());
  useEffect(() => {
    if (uploadedCount > 0) notifyUploaded();
  }, [uploadedCount]);

  const handleFiles = (files: File[]) => {
    if (running || files.length === 0) return;
    const problems: string[] = [];
    const valid = files.filter((f) => {
      const problem = validateFile(f);
      if (problem) problems.push(`${f.name}: ${problem}`);
      return !problem;
    });
    const duplicates = documentUploads.add(valid);
    setRejected([...problems, ...duplicates.map((name) => `${name}: already in the list`)]);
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
      typeId, departmentIds: selectedDepts, scopeType, scopeId, keepVerbatim,
    });
    if (!allDone) return; // the list shows what failed
    onOpenChange(false);
    setTypeId("");
    setSelectedDepts([]);
    setScopeType("global");
    setScopeId("");
    setKeepVerbatim(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="text-xl font-heading">Upload Document</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-4 mt-2 min-w-0">
          {/* Drag & drop zone */}
          <div className="flex flex-col gap-2 min-w-0">
            <Label>Files</Label>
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
                  {dragOver ? "Drop files here" : "Drag & drop or click to browse"}
                </p>
                <p className="text-xs text-muted-foreground mt-0.5">
                  PDF, DOCX, XLSX, CSV, TXT, MD, PPTX · Max 50 MB each
                </p>
              </div>
            </div>

            {items.length > 0 && (
              <ul className="border rounded-lg divide-y max-h-60 overflow-y-auto bg-background" aria-label="Selected files">
                {items.map((item) => (
                  <UploadRow key={item.id} item={item} removable={!running && item.status !== "done"} />
                ))}
              </ul>
            )}

            {started && (
              <div className="flex flex-col gap-1">
                <progress
                  className="w-full h-2 appearance-none rounded-full overflow-hidden bg-muted [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary [&::-moz-progress-bar]:bg-primary"
                  aria-label="Upload progress"
                  max={items.length}
                  value={done + failed}
                />
                <p aria-live="polite" className="text-xs text-muted-foreground">
                  {done} of {items.length} uploaded, {failed} failed
                </p>
              </div>
            )}

            {rejected.length > 0 && (
              <div
                role="alert"
                className="text-destructive text-xs bg-destructive/10 px-3 py-2 rounded-lg max-h-32 overflow-y-auto"
              >
                <p className="font-medium">Not added:</p>
                <ul>
                  {rejected.map((message, index) => (
                    <li key={index} className="break-words">{message}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          <fieldset disabled={locked} className="contents">
            {/* Knowledge Type */}
            <div className="flex flex-col gap-2">
              <Label>Knowledge Type</Label>
              <Select value={typeId} disabled={locked} onValueChange={(v) => setTypeId(v ?? "")}>
                <SelectTrigger className="bg-background w-full">
                  {typeId ? (() => { const t = types.find(x => x.id === typeId); return t ? (
                    <div className="flex items-center gap-2">
                      <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: t.color }} />
                      <span>{t.name}</span>
                    </div>
                  ) : <SelectValue placeholder={typePlaceholder} />; })() : <SelectValue placeholder={typePlaceholder} />}
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="">None</SelectItem>
                  {types.map((t) => (
                    <SelectItem key={t.id} value={t.id}>
                      <div className="flex items-center gap-2">
                        <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: t.color }} />
                        {t.name}
                      </div>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {typeMissing && (
                <p className="text-xs text-amber-600 dark:text-amber-400">
                  Files uploaded together share one Knowledge Type. Select it to continue.
                </p>
              )}
            </div>

            {/* Verbatim mode — skip wiki, keep original exact */}
            <div className="flex flex-col gap-1.5">
              <label className="flex items-start gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={keepVerbatim}
                  onChange={(e) => setKeepVerbatim(e.target.checked)}
                  className="rounded border-border mt-0.5"
                />
                <span className="text-sm font-medium text-foreground">
                  Keep verbatim — skip wiki generation
                </span>
              </label>
              <p className="text-xs text-muted-foreground ml-6">
                Use for official or high-fidelity documents (contracts, decrees, regulations).
                The document is stored and searched exactly as-is, skipping AI summarization or rewriting.
              </p>
            </div>

            {/* Department access control */}
            <div className="flex flex-col gap-1.5">
              <Label>Departments</Label>
              <p className="text-xs text-muted-foreground">
                Select which departments can access this document. Leave empty for global access.
              </p>
              <div className="border rounded-lg p-2 max-h-40 overflow-y-auto bg-background">
                {departments.length === 0 ? (
                  <span className="text-xs text-muted-foreground">No departments available</span>
                ) : (
                  departments.map((d) => (
                    <label
                      key={d.id}
                      className="flex items-center gap-2 px-2 py-1.5 rounded hover:bg-muted cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={selectedDepts.includes(d.id)}
                        onChange={() => toggleDept(d.id)}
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
                        <button type="button" onClick={() => toggleDept(id)} className="hover:text-destructive">×</button>
                      </span>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Visibility / Scope */}
            <div className="flex flex-col gap-2">
              <Label>Visibility</Label>
              <Select value={scopeType} disabled={locked} onValueChange={(v) => {
                const val = v ?? "global";
                setScopeType(val);
                if (val === "global") setScopeId("");
              }}>
                <SelectTrigger className="bg-background w-full">
                  <div className="flex items-center gap-2">
                    <span className="material-symbols-outlined" style={{ fontSize: 14 }}>
                      {scopeType === "global" ? "public" : "folder_special"}
                    </span>
                    <span className="capitalize">{scopeType === "project" ? "Workspace" : scopeType}</span>
                  </div>
                </SelectTrigger>
                <SelectContent className="min-w-[220px]">
                  <SelectItem value="global">
                    <div className="flex items-center gap-2">
                      <span className="material-symbols-outlined" style={{ fontSize: 14 }}>public</span>
                      Global
                    </div>
                  </SelectItem>
                  <SelectItem value="project">
                    <div className="flex items-center gap-2">
                      <span className="material-symbols-outlined" style={{ fontSize: 14 }}>folder_special</span>
                      Workspace
                    </div>
                  </SelectItem>
                </SelectContent>
              </Select>
              {scopeType === "global" && (
                <p className="text-xs text-amber-600 dark:text-amber-400 flex items-start gap-1.5 mt-0.5">
                  <span className="material-symbols-outlined shrink-0" style={{ fontSize: 13, marginTop: 1 }}>warning</span>
                  Document content will be compiled into the shared wiki and visible to all employees — including those without access to the original file. Only upload if the content is not sensitive.
                </p>
              )}
            </div>

            {scopeType === "project" && (
              <div className="flex flex-col gap-1.5">
                <Label>Target Workspace</Label>
                <Select value={scopeId} disabled={locked} onValueChange={(v) => setScopeId(v ?? "")}>
                  <SelectTrigger className="bg-background">
                    <span>{scopeId ? (projects.find(p => p.id === scopeId)?.name ?? "Select...") : "Select workspace..."}</span>
                  </SelectTrigger>
                  <SelectContent>
                    {projects.map((p) => (
                      <SelectItem key={p.id} value={p.id}>
                        {p.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
          </fieldset>

          {running && (
            <p className="text-xs text-muted-foreground">
              Uploads continue if you close this window. Keep this browser tab open.
            </p>
          )}

          <div className="flex flex-wrap justify-end gap-2 mt-2">
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {running ? "Close" : "Cancel"}
            </Button>
            {items.length > 1 && (running ? (
              <Button variant="outline" disabled={stopping} onClick={() => documentUploads.stop()}>
                {stopping ? "Stopping..." : "Stop"}
              </Button>
            ) : (
              <Button
                variant="outline"
                onClick={() => {
                  documentUploads.reset();
                  setRejected([]);
                }}
              >
                Clear list
              </Button>
            ))}
            <Button
              disabled={items.length === 0 || running || typeMissing}
              onClick={handleUpload}
              className="bg-primary text-primary-foreground hover:bg-primary/90"
            >
              {running ? (
                <span className="flex items-center gap-2">
                  <span className="material-symbols-outlined animate-spin text-sm">
                    progress_activity
                  </span>
                  Uploading...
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
