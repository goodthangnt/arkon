"use client";

import type { Grant, Role } from "@/lib/access";
import { msg } from "@/lib/i18n/dictionary";
import { useI18n } from "@/lib/i18n/provider";

/** Rights by pair: true = more than view, which depends on the role, false = view, missing = no access. */
export type GrantMap = Record<string, boolean>;

export const pairKey = (departmentId: string, typeId: string) => `${departmentId}:${typeId}`;

export function toGrantMap(grants: Grant[]): GrantMap {
  return Object.fromEntries(grants.map((g) => [pairKey(g.department_id, g.knowledge_type_id), g.can_upload]));
}

export function toGrantList(map: GrantMap) {
  return Object.entries(map).map(([key, can_upload]) => {
    const [department_id, knowledge_type_id] = key.split(":");
    return { department_id, knowledge_type_id, can_upload };
  });
}

const ADD_LEVELS = { contributor: msg("View and submit"), knowledge_manager: msg("View and upload") };

/** What a grant allows for a role. A viewer only views, even with a stored upload right. */
export function grantLabel(role: string, grant: Grant) {
  const more = grant.can_upload || grant.can_submit;
  return more && (role === "contributor" || role === "knowledge_manager") ? ADD_LEVELS[role] : msg("View||right");
}

type Named = { id: string; name: string };

const SELECT =
  "h-8 w-full min-w-36 rounded-md border border-input bg-background px-2 text-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50";

export function GrantEditor({ role, departments, types, value, onChange }: {
  role: Role;
  departments: Named[];
  types: Named[];
  value: GrantMap;
  onChange: (value: GrantMap) => void;
}) {
  const { t } = useI18n();

  if (role === "admin") {
    return (
      <p className="rounded-lg bg-secondary/50 px-3 py-2 text-sm">
        {t("Administrators have full access to every department and knowledge type.")}
      </p>
    );
  }
  if (departments.length === 0 || types.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        {t("Create at least one department and one knowledge type before you give access.")}
      </p>
    );
  }

  const isViewer = role === "viewer";
  const keepsUpload = isViewer && Object.values(value).includes(true);

  const set = (departmentId: string, typeIds: string[], level: string) => {
    const next = { ...value };
    for (const typeId of typeIds) {
      const key = pairKey(departmentId, typeId);
      if (level === "none") delete next[key];
      else next[key] = level === "upload";
    }
    onChange(next);
  };
  const levels = (
    <>
      <option value="none">{t("No access")}</option>
      <option value="view">{t("View||right")}</option>
      {role !== "viewer" && <option value="upload">{t(ADD_LEVELS[role])}</option>}
    </>
  );

  return (
    <div className="flex flex-col gap-2 min-w-0">
      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
            <tr>
              <th scope="col" className="px-3 py-2 font-medium">{t("Department")}</th>
              {types.map((type) => (
                <th key={type.id} scope="col" className="px-2 py-2 font-medium">{type.name}</th>
              ))}
              <th scope="col" className="px-2 py-2 font-medium">{t("All types of the department")}</th>
            </tr>
          </thead>
          <tbody>
            {departments.map((d) => (
              <tr key={d.id} className="border-t border-border">
                <th scope="row" className="min-w-32 px-3 py-2 text-left font-medium">{d.name}</th>
                {types.map((type) => {
                  const right = value[pairKey(d.id, type.id)];
                  return (
                    <td key={type.id} className="px-2 py-2">
                      <select
                        aria-label={t("Access to {type} in {department}", { type: type.name, department: d.name })}
                        value={right === undefined ? "none" : right && !isViewer ? "upload" : "view"}
                        onChange={(e) => set(d.id, [type.id], e.target.value)}
                        className={`${SELECT} ${right === undefined ? "text-muted-foreground" : "font-medium"}`}
                      >
                        {levels}
                      </select>
                    </td>
                  );
                })}
                <td className="px-2 py-2">
                  <select
                    aria-label={t("Set all types of {department}", { department: d.name })}
                    value=""
                    onChange={(e) => set(d.id, types.map((type) => type.id), e.target.value)}
                    className={`${SELECT} text-muted-foreground`}
                  >
                    <option value="" disabled>{t("Set all…")}</option>
                    {levels}
                  </select>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {keepsUpload && (
        <p className="text-xs text-muted-foreground">
          {t("This person also has stored upload rights. A viewer cannot use them; they apply again when the role changes to contributor or knowledge manager.")}
        </p>
      )}
    </div>
  );
}
