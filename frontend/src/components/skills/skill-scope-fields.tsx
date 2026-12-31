"use client";

import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger } from "@/components/ui/select";
import { uploadDepartments } from "@/lib/access";
import { useAuth } from "@/lib/auth";
import { useI18n } from "@/lib/i18n/provider";

const SCOPE_ICONS: Record<string, string> = { global: "public", department: "corporate_fare" };

type SkillScopeFieldsProps = {
  /** Keeps the ids of the checkboxes unique on the page. */
  idPrefix: string;
  departments: { id: string; name: string }[];
  scopeType: string;
  departmentIds: string[];
  onChange: (scopeType: string, departmentIds: string[]) => void;
};

/**
 * Who sees a skill. Only administrators may offer one to everybody; others choose
 * among the departments where they may upload.
 */
export function SkillScopeFields({ idPrefix, departments, scopeType, departmentIds, onChange }: SkillScopeFieldsProps) {
  const { user, isAdmin } = useAuth();
  const { t, label } = useI18n();
  const offered = user ? uploadDepartments(user, departments) : [];

  return (
    <>
      {isAdmin && (
        <div className="grid gap-2">
          <Label>{t("Visibility")}</Label>
          <Select value={scopeType} onValueChange={(v) => onChange(v || "global", v === scopeType ? departmentIds : [])}>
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
        <fieldset className="grid gap-2">
          <legend className="text-sm font-medium mb-2">{t("Target Departments")}</legend>
          <div className="bg-secondary/5 rounded-xl border border-border p-3 max-h-[200px] overflow-y-auto custom-scrollbar grid gap-2">
            {offered.map((d) => (
              <div key={d.id} className="flex items-center gap-2 group/item">
                <Checkbox
                  id={`${idPrefix}-dept-${d.id}`}
                  checked={departmentIds.includes(d.id)}
                  onCheckedChange={(checked) =>
                    onChange(scopeType, checked ? [...departmentIds, d.id] : departmentIds.filter((id) => id !== d.id))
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
