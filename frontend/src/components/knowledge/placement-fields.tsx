"use client";

import type { ReactNode } from "react";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { documentDepartments, documentTypes } from "@/lib/access";
import { useAuth } from "@/lib/auth";
import { useI18n } from "@/lib/i18n/provider";

type KnowledgeType = { id: string; name: string; color: string };
type Department = { id: string; name: string };

/**
 * The knowledge type and the departments of a document. Each choice limits the
 * other one to the pairs where the person may upload.
 */
export function PlacementFields({
  types, departments, typeId, departmentIds, onTypeChange, onDepartmentsChange,
  typePlaceholder, typeRequired = false, disabled = false, children,
}: {
  types: KnowledgeType[];
  departments: Department[];
  typeId: string;
  departmentIds: string[];
  onTypeChange: (id: string) => void;
  onDepartmentsChange: (ids: string[]) => void;
  typePlaceholder: string;
  /** Do not offer an empty type, because it cannot be saved. */
  typeRequired?: boolean;
  disabled?: boolean;
  /** Shown between the two fields. */
  children?: ReactNode;
}) {
  const { user, isAdmin } = useAuth();
  const { t } = useI18n();
  if (!user) return null;

  const offeredTypes = documentTypes(user, types, departmentIds);
  const offeredDepartments = documentDepartments(user, departments, typeId || undefined);
  const chosenType = types.find((type) => type.id === typeId);
  const toggle = (id: string) =>
    onDepartmentsChange(departmentIds.includes(id) ? departmentIds.filter((d) => d !== id) : [...departmentIds, id]);

  return (
    <>
      <div className="flex flex-col gap-2">
        <Label htmlFor="placement-type">{t("Knowledge Type")}</Label>
        <Select value={typeId} disabled={disabled} onValueChange={(v) => onTypeChange(v ?? "")}>
          <SelectTrigger id="placement-type" className="bg-background w-full">
            {chosenType ? <TypeName type={chosenType} /> : <SelectValue placeholder={typePlaceholder} />}
          </SelectTrigger>
          <SelectContent>
            {!typeRequired && <SelectItem value="">{t("None")}</SelectItem>}
            {offeredTypes.map((type) => (
              <SelectItem key={type.id} value={type.id}><TypeName type={type} /></SelectItem>
            ))}
          </SelectContent>
        </Select>
        {offeredTypes.length === 0 && departmentIds.length > 0 && (
          <p className="text-xs text-amber-600 dark:text-amber-400">
            {t("You may not upload the same knowledge type to all chosen departments. Choose fewer departments.")}
          </p>
        )}
      </div>

      {children}

      <fieldset disabled={disabled} className="flex flex-col gap-1.5 min-w-0">
        <legend className="mb-1.5 text-sm font-medium">{t("Departments")}</legend>
        <p className="text-xs text-muted-foreground">
          {isAdmin
            ? t("People with access to a chosen department and this knowledge type can see the document.")
            : t("Only departments and knowledge types where you may upload are offered.")}
        </p>
        <div className={`border rounded-lg p-2 max-h-40 overflow-y-auto bg-background ${disabled ? "opacity-60" : ""}`}>
          {offeredDepartments.length === 0 ? (
            <span className="text-xs text-muted-foreground">{t("No departments available")}</span>
          ) : (
            offeredDepartments.map((d) => (
              <label
                key={d.id}
                className={`flex items-center gap-2 px-2 py-1.5 rounded hover:bg-muted ${disabled ? "cursor-not-allowed" : "cursor-pointer"}`}
              >
                <input
                  type="checkbox"
                  checked={departmentIds.includes(d.id)}
                  onChange={() => toggle(d.id)}
                  className="rounded border-border"
                />
                <span className="text-sm">{d.name}</span>
              </label>
            ))
          )}
        </div>
        {(departmentIds.length === 0 || !typeId) && (
          <p className="text-xs text-amber-600 dark:text-amber-400 flex items-start gap-1.5 mt-0.5">
            <span aria-hidden="true" className="material-symbols-outlined shrink-0" style={{ fontSize: 13, marginTop: 1 }}>warning</span>
            {isAdmin
              ? t("Without a department or type, only administrators can see this document.")
              : t("Choose a knowledge type and at least one department to continue.")}
          </p>
        )}
      </fieldset>
    </>
  );
}

function TypeName({ type }: { type: KnowledgeType }) {
  return (
    <span className="flex items-center gap-2">
      <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: type.color }} />
      {type.name}
    </span>
  );
}
