"use client";

import { useId } from "react";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger } from "@/components/ui/select";
import { useI18n } from "@/lib/i18n/provider";

type Option = { id: string; name: string; color?: string };

/** Both filters of the document list, side by side. */
export function KnowledgeFilters({
  types, selectedType, onSelectType, departments, selectedDepartment, onSelectDepartment,
}: {
  types: Option[];
  selectedType: string | null;
  onSelectType: (id: string | null) => void;
  departments: Option[];
  selectedDepartment: string | null;
  onSelectDepartment: (id: string | null) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="grid grid-cols-2 gap-3 max-w-[37rem]">
      <Filter
        label={t("Knowledge Type")} all={t("All Types")}
        options={types} selected={selectedType} onSelect={onSelectType}
      />
      {departments.length > 0 && (
        <Filter
          label={t("Department")} all={t("All Departments")}
          options={departments} selected={selectedDepartment} onSelect={onSelectDepartment}
        />
      )}
    </div>
  );
}

function Filter({ label, all, options, selected, onSelect }: {
  label: string;
  /** Name of the choice without a filter. */
  all: string;
  options: Option[];
  selected: string | null;
  onSelect: (id: string | null) => void;
}) {
  const id = useId();
  const chosen = options.find((o) => o.id === selected);
  return (
    <div className="flex flex-col gap-1.5 min-w-0">
      <Label htmlFor={id}>{label}</Label>
      <Select value={selected ?? ""} onValueChange={(v) => onSelect(v || null)}>
        <SelectTrigger id={id} title={chosen?.name} className="w-full min-w-0 bg-card">
          {chosen ? <Name option={chosen} className="truncate" /> : <span className="truncate">{all}</span>}
        </SelectTrigger>
        <SelectContent alignItemWithTrigger={false}>
          <SelectItem value="">{all}</SelectItem>
          {options.map((option) => (
            <SelectItem key={option.id} value={option.id} className="*:first:shrink *:first:whitespace-normal">
              <Name option={option} className="break-words" />
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

function Name({ option, className }: { option: Option; className: string }) {
  return (
    <span className="flex items-center gap-2 min-w-0">
      {option.color && (
        <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: option.color }} />
      )}
      <span className={`min-w-0 ${className}`}>{option.name}</span>
    </span>
  );
}
