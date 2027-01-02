"use client";

import React from "react";
import { ScopeBadge } from "@/components/shared/scope-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/shared/empty-state";
import { Skill } from "./skill-card";
import { api, apiUpload } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { isCompletePlace, placeOfSkill } from "./skill-place";
import { SkillScopeFields } from "./skill-scope-fields";

type SkillTableProps = {
  skills: Skill[];
  loading: boolean;
  onDelete: (id: string, name: string) => void;
  onRefresh: () => void;
  onClick: (slug: string) => void;
  onSearch: (q: string) => void;
  total: number;
  search: string;
};

export function SkillTable({
  skills,
  loading,
  onDelete,
  onRefresh,
  onClick,
  onSearch,
  total,
  search,
}: SkillTableProps) {
  const { t, label, formatDate } = useI18n();
  const [editSkill, setEditSkill] = React.useState<Skill | null>(null);
  const [uploadSkill, setUploadSkill] = React.useState<Skill | null>(null);
  const [searchInput, setSearchInput] = React.useState(search);

  return (
    <div className="flex flex-col gap-2">
      {/* Search bar + stats */}
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-2">
          <div className="relative">
            <span className="material-symbols-outlined text-sm text-muted-foreground absolute left-3 top-1/2 -translate-y-1/2">
              search
            </span>
            <input
              type="text"
              value={searchInput}
              onChange={(e) => {
                const val = e.target.value;
                setSearchInput(val);
                onSearch(val);
              }}
              placeholder={t("Search skills...")}
              className="h-9 pl-9 pr-3 text-sm rounded-lg border border-input bg-background focus:outline-none focus:ring-2 focus:ring-primary focus:border-primary w-[280px] placeholder:text-muted-foreground"
            />
            {searchInput && (
              <button
                type="button"
                onClick={() => { setSearchInput(""); onSearch(""); }}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
              >
                <span className="material-symbols-outlined text-sm">close</span>
              </button>
            )}
          </div>
        </div>
        <span className="text-xs text-muted-foreground tabular-nums">
          {total === 1 ? t("{n} skill", { n: total }) : t("{n} skills", { n: total })}
        </span>
      </div>

      {/* Table Container */}
      <div className="bg-card rounded-xl border border-border shadow-sahara overflow-hidden">
        {loading ? (
          <div className="flex items-center justify-center py-24">
            <span className="material-symbols-outlined text-3xl text-muted-foreground animate-spin">progress_activity</span>
          </div>
        ) : skills.length === 0 ? (
          <EmptyState
            icon="smart_toy"
            title={search ? t("No results found") : t("No skills found")}
            description={search ? t("No skills matching \"{query}\"", { query: search }) : t("Upload skills to start building your AI library.")}
          />
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent border-b border-border/50">
                <TableHead className="text-[11px] uppercase tracking-wider font-bold text-muted-foreground">{t("Skill")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-bold text-muted-foreground">{t("Version")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-bold text-muted-foreground">{t("Visibility")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-bold text-muted-foreground">{t("Department")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-bold text-muted-foreground">{t("Knowledge Type")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-bold text-muted-foreground">{t("Status")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-bold text-muted-foreground">{t("Updated")}</TableHead>
                <TableHead className="text-[11px] uppercase tracking-wider font-bold text-muted-foreground text-right w-[80px]"></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {skills.map((skill) => (
                <TableRow
                  key={skill.id}
                  className="group hover:bg-secondary/30 transition-colors border-b border-border/40"
                >
                  {/* Skill Name */}
                  <TableCell>
                    <div className="flex items-center gap-2.5 py-0.5">
                      <div className="w-6 h-6 rounded-md bg-secondary/40 flex items-center justify-center shrink-0 transition-colors group-hover:bg-secondary/60">
                        <span className="material-symbols-outlined text-muted-foreground text-[16px] group-hover:scale-110 transition-transform duration-300">auto_awesome</span>
                      </div>
                      <div className="flex items-center gap-2 min-w-0">
                        <span
                          className="text-sm font-medium text-foreground truncate max-w-[400px] group-hover:text-primary transition-colors font-manrope cursor-pointer hover:underline underline-offset-4 decoration-primary/30"
                          onClick={() => onClick(skill.slug)}
                        >
                          {skill.name}
                        </span>
                        {skill.is_system && (
                          <span className="inline-flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider px-1.5 py-0.5 rounded-md bg-amber-500/10 text-amber-600 border border-amber-500/20 shrink-0">
                            <span className="material-symbols-outlined text-[11px]">lock</span>
                            {t("System")}
                          </span>
                        )}
                      </div>
                    </div>
                  </TableCell>

                  {/* Version */}
                  <TableCell>
                    <Badge variant="outline" className="bg-secondary/50 border-border text-[10px] font-mono font-bold px-2 py-0 h-5">
                      {/* i18n-ignore: version number */}
                      v{skill.current_version}
                    </Badge>
                  </TableCell>

                  {/* Visibility */}
                  <TableCell>
                    <ScopeBadge scopeType={placeOfSkill(skill).scopeType} />
                  </TableCell>


                  {/* Department */}
                  <TableCell>
                    <div className="flex items-center gap-1.5 overflow-x-auto max-w-[180px] [scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden">
                      {skill.department_names && skill.department_names.length > 0 ? (
                        skill.department_names.map((dept, idx) => (
                          <div key={idx} className="flex items-center gap-1 text-[10px] text-muted-foreground font-semibold uppercase tracking-wider bg-secondary/30 px-1.5 py-0.5 rounded-md shrink-0 whitespace-nowrap">
                            <span className="material-symbols-outlined text-[12px]">corporate_fare</span>
                            {dept}
                          </div>
                        ))
                      ) : (
                        <div className="flex items-center gap-1 text-[10px] text-muted-foreground font-semibold uppercase tracking-wider">
                          <span className="material-symbols-outlined text-[12px]">public</span>
                          {t("Global")}
                        </div>
                      )}
                    </div>
                  </TableCell>

                  {/* Knowledge type */}
                  <TableCell>
                    <span className="text-xs text-muted-foreground">
                      {skill.knowledge_type_name ?? (skill.department_ids?.length ? t("Missing, only administrators see it") : "—")}
                    </span>
                  </TableCell>

                  {/* Status */}
                  <TableCell>
                    <div className="flex items-center gap-1.5">
                      <span className={`w-2 h-2 rounded-full ${skill.status === "active" ? "bg-green-500 shadow-[0_0_8px_rgba(34,197,94,0.4)]" :
                        skill.status === "deleting" ? "bg-destructive animate-pulse" : "bg-yellow-500"
                        }`} />
                      <span className="text-[11px] font-bold uppercase tracking-widest text-muted-foreground">
                        {label("skillStatus", skill.status)}
                      </span>
                    </div>
                  </TableCell>

                  {/* Updated At */}
                  <TableCell>
                    <span className="text-xs text-muted-foreground tabular-nums font-manrope">
                      {formatDate(skill.updated_at)}
                    </span>
                  </TableCell>

                  {/* Actions */}
                  <TableCell className="text-right" onClick={(e) => e.stopPropagation()}>
                    {skill.can_edit && (
                      <DropdownMenu>
                        <DropdownMenuTrigger className="inline-flex items-center justify-center h-8 w-8 rounded-full hover:bg-secondary text-muted-foreground transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                          <span className="material-symbols-outlined text-lg">more_vert</span>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end" className="w-40 rounded-xl shadow-xl border-border">
                                                      <DropdownMenuItem onClick={() => setEditSkill(skill)} className="flex items-center gap-2 py-2.5 cursor-pointer">
                              <span className="material-symbols-outlined text-base">edit</span>
                              {t("Edit Skill")}
                            </DropdownMenuItem>
                          <DropdownMenuSeparator className="bg-border/50" />
                            <DropdownMenuItem
                              onClick={() => onDelete(skill.id, skill.name)}
                              className="flex items-center gap-2 py-2.5 text-destructive focus:text-destructive cursor-pointer"
                            >
                              <span className="material-symbols-outlined text-base">delete</span>
                              {t("Delete")}
                            </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </div>
      {editSkill && (
        <EditSkillDialog
          skill={editSkill}
          onClose={() => setEditSkill(null)}
          onSaved={() => { setEditSkill(null); onRefresh(); }}
        />
      )}
      {uploadSkill && (
        <UploadVersionDialog
          skill={uploadSkill}
          onClose={() => setUploadSkill(null)}
          onUploaded={() => { setUploadSkill(null); onRefresh(); }}
        />
      )}
    </div>
  );
}

function EditSkillDialog({
  skill,
  onClose,
  onSaved,
}: {
  skill: Skill;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t } = useI18n();
  const [name, setName] = React.useState(skill.name);
  const [place, setPlace] = React.useState(() => placeOfSkill(skill));
  const [saving, setSaving] = React.useState(false);
  const [error, setError] = React.useState("");

  const isNameValid = /^[a-zA-Z0-9\s\-_À-ỹ]+$/.test(name);

  const handleSave = async () => {
    if (!isNameValid) return;
    setSaving(true);
    setError("");
    try {
      await api(`/api/skills/${skill.id}`, {
        method: "PATCH",
        body: {
          name: name || undefined,
          scope_type: place.scopeType,
          department_ids: place.scopeType === "department" ? place.departmentIds : [],
          knowledge_type_id: place.scopeType === "department" ? place.typeId : null,
        },
      });
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to save"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="sm:max-w-md rounded-2xl">
        <DialogHeader>
          <DialogTitle className="text-xl font-serif">{t("Edit Skill")}</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-4 mt-2">
          <div className="flex flex-col gap-1.5">
            <Label className="text-xs font-bold uppercase tracking-wider text-muted-foreground">{t("Skill Name")}</Label>
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              className={cn("bg-background rounded-xl h-11", !isNameValid && "border-destructive focus-visible:ring-destructive")}
              placeholder={t("e.g. Data Analyst")}
            />
            {!isNameValid && (
              <p className="text-[11px] text-destructive font-medium animate-in fade-in slide-in-from-top-1">
                {t("Name contains invalid characters. Use only letters, numbers, spaces, - and _.")}
              </p>
            )}
          </div>

          <SkillScopeFields idPrefix="edit" place={place} onChange={setPlace} />

          {error && (
            <div className="text-destructive text-[11px] font-bold bg-destructive/5 px-3 py-2 rounded-xl flex items-center gap-2 border border-destructive/10">
              <span className="material-symbols-outlined text-sm">error</span>
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2 mt-4">
            <Button variant="ghost" onClick={onClose} className="rounded-xl h-11 px-6">{t("Cancel")}</Button>
            <Button
              disabled={saving || !isNameValid || !isCompletePlace(place)}
              onClick={handleSave}
              className="bg-primary text-primary-foreground hover:bg-primary/90 rounded-xl h-11 px-8 font-bold shadow-lg shadow-primary/20"
            >
              {saving ? (
                <span className="flex items-center gap-2">
                  <span className="material-symbols-outlined animate-spin text-sm">progress_activity</span>
                  {t("Saving...")}
                </span>
              ) : t("Save Changes")}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function UploadVersionDialog({
  skill,
  onClose,
  onUploaded,
}: {
  skill: Skill;
  onClose: () => void;
  onUploaded: () => void;
}) {
  const { t, rich } = useI18n();
  const [isUploading, setIsUploading] = React.useState(false);
  const [error, setError] = React.useState("");
  const fileInputRef = React.useRef<HTMLInputElement>(null);

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    if (!file.name.endsWith(".zip")) {
      setError(t("Please select a ZIP file"));
      return;
    }

    setIsUploading(true);
    setError("");

    const formData = new FormData();
    formData.append("file", file);

    const uploadUrl = `/api/skills/${skill.slug}/reupload`;

    try {
      await apiUpload(uploadUrl, formData);
      onUploaded();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to upload"));
    } finally {
      setIsUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="sm:max-w-md rounded-2xl">
        <DialogHeader>
          <DialogTitle className="text-xl font-serif">{t("Upload New Version")}</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-6 mt-4 items-center py-4">
          <div className="w-20 h-20 rounded-full bg-primary/5 flex items-center justify-center text-primary animate-in zoom-in-50 duration-500">
            <span className="material-symbols-outlined text-4xl">cloud_upload</span>
          </div>

          <div className="text-center space-y-1">
            <p className="text-sm font-medium text-foreground">{rich("Update {name}", { name: <span className="text-primary font-bold">{skill.name}</span> })}</p>
            <p className="text-xs text-muted-foreground px-8">{t("Upload a new ZIP package to replace the current files and create a new version.")}</p>
          </div>

          <div className="w-full">
            <Button
              className="w-full h-12 rounded-xl bg-primary text-primary-foreground font-bold shadow-lg shadow-primary/20 gap-2"
              onClick={() => fileInputRef.current?.click()}
              disabled={isUploading}
            >
              {isUploading ? (
                <span className="material-symbols-outlined animate-spin text-lg">progress_activity</span>
              ) : (
                <span className="material-symbols-outlined text-lg">upload_file</span>
              )}
              {isUploading ? t("Uploading...") : t("Select ZIP Package")}
            </Button>
            <input
              type="file"
              ref={fileInputRef}
              className="hidden"
              accept=".zip"
              onChange={handleUpload}
            />
          </div>

          {error && (
            <div className="w-full text-destructive text-[11px] font-bold bg-destructive/5 px-3 py-2 rounded-xl flex items-center gap-2 border border-destructive/10 animate-in fade-in slide-in-from-top-1">
              <span className="material-symbols-outlined text-sm">error</span>
              {error}
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
