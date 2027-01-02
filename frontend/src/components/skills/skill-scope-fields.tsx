"use client";

import { useEffect, useState } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger } from "@/components/ui/select";
import { uploadDepartments, uploadTypes } from "@/lib/access";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useI18n } from "@/lib/i18n/provider";
import type { SkillPlace } from "./skill-place";

const SCOPE_ICONS: Record<string, string> = { global: "public", department: "corporate_fare" };

type SkillScopeFieldsProps = {
  /** Keeps the ids of the checkboxes unique on the page. */
  idPrefix: string;
  place: SkillPlace;
  onChange: (place: SkillPlace) => void;
};

type Named = { id: string; name: string };

/**
 * Who sees a skill. Only administrators may offer one to everybody; others choose
 * among the pairs of department and knowledge type where they may upload. Each
 * choice limits the other one.
 */
export function SkillScopeFields({ idPrefix, place, onChange }: SkillScopeFieldsProps) {
  const { user, isAdmin } = useAuth();
  const { t, label } = useI18n();
  const [departments, setDepartments] = useState<Named[]>([]);
  const [types, setTypes] = useState<Named[]>([]);
  const { scopeType, departmentIds, typeId } = place;

  useEffect(() => {
    api<Named[]>("/api/departments").then(setDepartments).catch(() => {});
    api<Named[]>("/api/knowledge-types").then(setTypes).catch(() => {});
  }, []);

  const offered = user ? uploadDepartments(user, departments, typeId || undefined) : [];
  const offeredTypes = user ? uploadTypes(user, types, departmentIds) : [];

  return (
    <>
      {isAdmin && (
        <div className="grid gap-2">
          <Label>{t("Visibility")}</Label>
          <Select value={scopeType} onValueChange={(v) => v && v !== scopeType && onChange({ scopeType: v, departmentIds: [], typeId: "" })}>
            <SelectTrigger className="bg-secondary/5 h-11">
              <div className="flex items-center gap-2">
                <span className="material-symbols-outlined text-base text-muted-foreground">
                  {SCOPE_ICONS[scopeType]}
                </span>
                <span>{label("scope", scopeType)}</span>
              </div>
            </SelectTrigger>
            <SelectContent className="min-w-[240px]">
              <SelectItem value="global">
                <div className="flex items-center gap-2">
                  <span className="material-symbols-outlined text-base text-muted-foreground">{SCOPE_ICONS.global}</span>
                  {t("Global (All Departments)")}
                </div>
              </SelectItem>
              <SelectItem value="department">
                <div className="flex items-center gap-2">
                  <span className="material-symbols-outlined text-base text-muted-foreground">{SCOPE_ICONS.department}</span>
                  {t("Specific Departments")}
                </div>
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
      )}

      {scopeType === "department" && (
        <div className="grid gap-2">
          <Label htmlFor={`${idPrefix}-type`}>{t("Knowledge Type")}</Label>
          <Select value={typeId} onValueChange={(v) => onChange({ ...place, typeId: v || "" })}>
            <SelectTrigger id={`${idPrefix}-type`} className="bg-secondary/5 h-11 w-full">
              <span className={typeId ? "" : "text-muted-foreground"}>
                {types.find((type) => type.id === typeId)?.name ?? t("Select type")}
              </span>
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="">{t("None")}</SelectItem>
              {offeredTypes.map((type) => <SelectItem key={type.id} value={type.id}>{type.name}</SelectItem>)}
            </SelectContent>
          </Select>
          <p className="text-xs text-muted-foreground">
            {t("People with access to a chosen department and this knowledge type can use the skill.")}
          </p>
        </div>
      )}

      {scopeType === "department" && (
        <fieldset className="grid gap-2">
          <legend className="text-sm font-medium mb-2">{t("Target Departments")}</legend>
          <div className="bg-secondary/5 rounded-xl border border-border p-3 max-h-[200px] overflow-y-auto custom-scrollbar grid gap-2">
            {offered.map((d) => (
              <div key={d.id} className="flex items-center gap-2 group/item">
                <Checkbox
                  id={`${idPrefix}-dept-${d.id}`}
                  checked={departmentIds.includes(d.id)}
                  onCheckedChange={(checked) =>
                    onChange({ ...place, departmentIds: checked ? [...departmentIds, d.id] : departmentIds.filter((id) => id !== d.id) })
                  }
                />
                <label
                  htmlFor={`${idPrefix}-dept-${d.id}`}
                  className="text-sm font-medium leading-none cursor-pointer group-hover/item:text-primary transition-colors"
                >
                  {d.name}
                </label>
              </div>
            ))}
            {offered.length === 0 && (
              <span className="text-xs text-muted-foreground italic">{t("No departments available")}</span>
            )}
          </div>
        </fieldset>
      )}
    </>
  );
}
