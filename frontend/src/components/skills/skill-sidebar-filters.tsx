"use client";

import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n/provider";

type Named = { id: string; name: string };

type SkillSidebarFiltersProps = {
  departments: Named[];
  selectedDepartment: string | null;
  onSelectDepartment: (id: string | null) => void;
  types: Named[];
  selectedType: string | null;
  onSelectType: (id: string | null) => void;
};

export function SkillSidebarFilters({
  departments, selectedDepartment, onSelectDepartment, types, selectedType, onSelectType,
}: SkillSidebarFiltersProps) {
  const { t } = useI18n();

  return (
    <div className="w-full flex flex-col gap-4 animate-in fade-in slide-in-from-left-4 duration-700">
      <FilterCard
        title={t("Department")}
        allLabel={t("All Departments")}
        icon="corporate_fare"
        items={departments}
        selected={selectedDepartment}
        onSelect={onSelectDepartment}
      />
      <FilterCard
        title={t("Knowledge Type")}
        allLabel={t("All Types")}
        icon="category"
        items={types}
        selected={selectedType}
        onSelect={onSelectType}
      />
    </div>
  );
}

// --- Internal Helper Components ---

function FilterCard({ title, allLabel, icon, items, selected, onSelect }: {
  title: string;
  allLabel: string;
  icon: string;
  items: Named[];
  selected: string | null;
  onSelect: (id: string | null) => void;
}) {
  return (
    <div className="bg-card rounded-2xl p-5 border border-border shadow-sahara flex flex-col">
      <h4 className="mb-4 text-sm font-semibold text-foreground tracking-tight flex items-center gap-2">
        <span className="material-symbols-outlined text-primary/70 text-sm">{icon}</span>
        {title}
      </h4>
      <div className="flex flex-col gap-1 max-h-[250px] overflow-y-auto custom-scrollbar -mx-1 px-1">
        <FilterItem label={allLabel} icon="grid_view" active={selected === null} onClick={() => onSelect(null)} />
        {items.map((item) => (
          <FilterItem
            key={item.id}
            label={item.name}
            icon={icon}
            active={selected === item.id}
            onClick={() => onSelect(selected === item.id ? null : item.id)}
          />
        ))}
      </div>
    </div>
  );
}


interface FilterItemProps {
  label: string;
  icon: string;
  active: boolean;
  onClick: () => void;
}

function FilterItem({ label, icon, active, onClick }: FilterItemProps) {
  return (
    <button
      onClick={onClick}
      className={cn(
        "flex items-center gap-2.5 px-3 py-2 rounded-xl text-sm transition-all duration-300 group relative text-left",
        active 
          ? "bg-primary/10 text-primary font-bold shadow-[0_2px_12px_rgba(194,101,42,0.1)]" 
          : "text-muted-foreground hover:bg-secondary/40 hover:text-foreground"
      )}
    >
      <span className={cn(
        "material-symbols-outlined text-sm transition-all duration-300",
        active ? "scale-110" : "text-muted-foreground/30 group-hover:text-primary/40"
      )}>
        {icon}
      </span>
      <span className="truncate flex-1 font-manrope">{label}</span>
    </button>
  );
}
