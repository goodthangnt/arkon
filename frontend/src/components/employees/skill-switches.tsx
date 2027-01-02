"use client";

import { useEffect, useState } from "react";
import { pairKey, type GrantMap } from "@/components/employees/grant-editor";
import { Switch } from "@/components/ui/switch";
import { grantsAllowSkill } from "@/lib/access";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";

type Skill = {
  id: string;
  name: string;
  department_ids: string[];
  department_names: string[];
  knowledge_type_id: string | null;
  knowledge_type_name: string | null;
};

/**
 * The skills that the rights in the form allow, each with a switch. Skills that
 * are switched off but no longer allowed stay in the list of blocked ones, so
 * that they do not come back when the right is given again.
 */
export function SkillSwitches({ grants, blockedIds, onChange }: {
  grants: GrantMap;
  blockedIds: string[];
  onChange: (blockedIds: string[]) => void;
}) {
  const { t } = useI18n();
  const [skills, setSkills] = useState<Skill[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    api<{ items: Skill[] }>("/api/skills?limit=2000")
      .then((res) => { if (current) setSkills(res.items); })
      .catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, []);

  const allowed = (skills ?? []).filter((s) => grantsAllowSkill((d, type) => pairKey(d, type) in grants, s));
  let note = "";
  if (failed) note = t("The skills could not be loaded. The saved choice stays as it is.");
  else if (!skills) note = t("Loading...");
  else if (allowed.length === 0) note = t("The rights above do not allow any skill.");

  return (
    <div className="flex flex-col gap-2 min-w-0">
      <h3 className="text-sm font-medium">{t("AI Skills")}</h3>
      <p className="text-xs text-muted-foreground">
        {t("The skills that the rights above allow. Switch off those that this person and their MCP key must not use.")}
      </p>
      {note ? (
        <p role={failed ? "alert" : undefined} className="text-sm text-muted-foreground">{note}</p>
      ) : (
        <ul className="divide-y divide-border rounded-lg border border-border max-h-60 overflow-y-auto">
          {allowed.map((skill) => (
            <li key={skill.id} className="flex items-center justify-between gap-3 px-3 py-2">
              <div className="min-w-0">
                <p className="text-sm font-medium break-words">{skill.name}</p>
                <p className="text-xs text-muted-foreground">
                  {skill.department_ids.length === 0
                    ? t("For everybody")
                    : `${skill.department_names.join(", ")} · ${skill.knowledge_type_name}`}
                </p>
              </div>
              <Switch
                aria-label={t("May use {name}", { name: skill.name })}
                checked={!blockedIds.includes(skill.id)}
                onCheckedChange={(on) =>
                  onChange(on ? blockedIds.filter((id) => id !== skill.id) : [...blockedIds, skill.id])}
              />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
