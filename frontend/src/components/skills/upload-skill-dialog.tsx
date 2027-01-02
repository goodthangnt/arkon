"use client";

import { useState, useRef, useMemo, useEffect } from "react";
import { apiUpload, api, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n/provider";
import { canUploadAnywhere } from "@/lib/access";
import { emptyPlace, isCompletePlace } from "./skill-place";
import { SkillScopeFields } from "./skill-scope-fields";

type UploadSkillDialogProps = {
  onUploaded: () => void;
};

export function UploadSkillDialog({ onUploaded }: UploadSkillDialogProps) {
  const { user, isAdmin } = useAuth();
  const { t } = useI18n();
  const [isOpen, setIsOpen] = useState(false);
  const [uploadLoading, setUploadLoading] = useState(false);

  const [selectedFiles, setSelectedFiles] = useState<FileList | null>(null);
  const [place, setPlace] = useState(() => emptyPlace(isAdmin));
  const [force, setForce] = useState(false);
  const [conflictFiles, setConflictFiles] = useState<string[]>([]);

  const inputRef = useRef<HTMLInputElement>(null);

  const resetForm = () => {
    setSelectedFiles(null);
    setPlace(emptyPlace(isAdmin));
    setForce(false);
    setConflictFiles([]);
  };

  const handleUpload = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!selectedFiles || selectedFiles.length === 0) return;

    try {
      setUploadLoading(true);
      const formData = new FormData();
      for (let i = 0; i < selectedFiles.length; i++) {
        formData.append("files", selectedFiles[i]);
      }
      if (place.scopeType === "department") {
        place.departmentIds.forEach((id) => formData.append("department_ids", id));
        formData.append("knowledge_type_id", place.typeId);
      }

      if (force) {
        formData.append("force", "true");
      }

      await apiUpload("/api/skills/upload", formData);
      onUploaded();
      setIsOpen(false);
      resetForm();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setConflictFiles((err.data as any)?.detail?.conflicts || []);
      } else {
        alert(err instanceof Error ? err.message : t("Upload failed"));
      }
    } finally {
      setUploadLoading(false);
    }
  };


  return (
    <Dialog open={isOpen} onOpenChange={(open) => {
      setIsOpen(open);
      if (!open) resetForm();
    }}>
      {user && canUploadAnywhere(user) && (
        <DialogTrigger
          render={
            <Button className="bg-primary text-primary-foreground hover:bg-primary/90 shadow-sahara">
              <span className="material-symbols-outlined text-base mr-1">upload</span>
              {t("Upload Skill")}
            </Button>
          }
        />
      )}
      <DialogContent className="sm:max-w-[500px]">
        <form onSubmit={handleUpload}>
          <DialogHeader>
            <DialogTitle className="text-xl font-heading">{t("Upload AI Skill")}</DialogTitle>
            <DialogDescription className="font-manrope">
              {t("Select one or more ZIP packages containing AI skills.")}
            </DialogDescription>
          </DialogHeader>

          <div className="grid gap-6 py-6">
            <div className="grid gap-2">
              <Label htmlFor="files">{t("Skill Packages (ZIP)")}</Label>
              <Input
                id="files"
                type="file"
                accept=".zip"
                multiple
                onChange={(e) => setSelectedFiles(e.target.files)}
                className="cursor-pointer bg-secondary/5 border-dashed border-2 hover:border-primary/50 transition-all py-8 h-auto"
              />
              {selectedFiles && selectedFiles.length > 0 && (
                <p className="text-[11px] text-primary font-medium animate-in fade-in">
                  {selectedFiles.length === 1
                    ? t("{n} file selected", { n: selectedFiles.length })
                    : t("{n} files selected", { n: selectedFiles.length })}
                </p>
              )}
            </div>

            <SkillScopeFields idPrefix="upload" place={place} onChange={setPlace} />

            {conflictFiles.length > 0 && (
              <div className="bg-destructive/5 border border-destructive/20 p-4 rounded-lg flex flex-col gap-2">
                <div className="flex items-center gap-2 text-destructive font-semibold text-sm">
                  <span className="material-symbols-outlined text-lg">warning</span>
                  {t("Duplicate names detected")}
                </div>
                <p className="text-xs text-muted-foreground">
                  {t("Existing skills: {names}. Overwrite them?", { names: conflictFiles.join(", ") })}{" "}
                  {t("They keep their departments and knowledge type; the choice above is for new skills.")}
                </p>
                <div className="flex items-center gap-2 mt-2">
                  <input
                    type="checkbox"
                    id="force-check"
                    checked={force}
                    onChange={(e) => setForce(e.target.checked)}
                    className="w-4 h-4 cursor-pointer"
                  />
                  <Label htmlFor="force-check" className="text-xs cursor-pointer">{t("I confirm to overwrite")}</Label>
                </div>
              </div>
            )}
          </div>

          <DialogFooter>
            <Button type="submit" disabled={uploadLoading || !selectedFiles || !isCompletePlace(place) || (conflictFiles.length > 0 && !force)}>
              {uploadLoading ? t("Processing...") : t("Start Upload")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
