"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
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
import { GrantEditor, toGrantList, toGrantMap, type GrantMap } from "@/components/employees/grant-editor";
import { SkillSwitches } from "@/components/employees/skill-switches";
import type { Grant, Role } from "@/lib/access";
import { useI18n } from "@/lib/i18n/provider";

const ROLES: Role[] = ["viewer", "contributor", "knowledge_manager", "admin"];

type Named = { id: string; name: string };
type Employee = {
  id: string;
  name: string;
  email: string;
  role: Role;
  grants: Grant[];
  blocked_skill_ids: string[];
  department_ids: string[];
};

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  employee: Employee | null; // null = create mode
  departments: Named[];
  types: Named[];
  onSaved: () => void;
};

export function EmployeeDialog({
  open,
  onOpenChange,
  employee,
  departments,
  types,
  onSaved,
}: Props) {
  const { t, label } = useI18n();
  const isEdit = !!employee;
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const [grants, setGrants] = useState<GrantMap>({});
  const [blockedSkillIds, setBlockedSkillIds] = useState<string[]>([]);
  const [deptIds, setDeptIds] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (employee) {
      setName(employee.name);
      setEmail(employee.email);
      setRole(employee.role);
      setGrants(toGrantMap(employee.grants));
      setBlockedSkillIds(employee.blocked_skill_ids);
      setDeptIds(employee.department_ids ?? []);
      setPassword("");
    } else {
      setName("");
      setEmail("");
      setPassword("");
      setRole("viewer");
      setGrants({});
      setBlockedSkillIds([]);
      setDeptIds([]);
    }
    setError("");
  }, [employee, open]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError("");

    try {
      const body: Record<string, unknown> = {
        name,
        email,
        role,
        grants: toGrantList(grants),
        ...(role !== "admin" && { blocked_skill_ids: blockedSkillIds }),
        department_ids: deptIds,
      };
      if (password) body.password = password;

      if (isEdit) {
        await api(`/api/employees/${employee.id}`, { method: "PUT", body });
      } else {
        if (!password) {
          setError(t("Password is required"));
          setSaving(false);
          return;
        }
        await api("/api/employees", { method: "POST", body });
      }

      onSaved();
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Save failed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-3xl max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="text-xl">
            {isEdit ? t("Edit Employee") : t("Add Employee")}
          </DialogTitle>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="flex flex-col gap-4 mt-2 min-w-0">
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="flex flex-col gap-2">
              <Label htmlFor="emp-name">{t("Name")}</Label>
              <Input
                id="emp-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
                className="bg-background"
              />
            </div>

            <div className="flex flex-col gap-2">
              <Label htmlFor="emp-email">{t("Email")}</Label>
              <Input
                id="emp-email"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                className="bg-background"
              />
            </div>

            <div className="flex flex-col gap-2">
              <Label htmlFor="emp-password">
                {isEdit ? t("Password (leave blank to keep current)") : t("Password")}
              </Label>
              <Input
                id="emp-password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={isEdit ? "••••••••" : t("Min 8 characters")}
                className="bg-background"
              />
            </div>

            <div className="flex flex-col gap-2">
              <Label htmlFor="emp-role">{t("Role")}</Label>
              <Select value={role} onValueChange={(v) => v && setRole(v as Role)}>
                <SelectTrigger id="emp-role" className="bg-background w-full">
                  <SelectValue>{(v: Role) => label("role", v)}</SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {ROLES.map((r) => (
                    <SelectItem key={r} value={r}>{label("role", r)}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="flex flex-col gap-2 min-w-0">
            <h3 className="text-sm font-medium">{t("Access rights")}</h3>
            <p className="text-xs text-muted-foreground">
              {role === "viewer"
                ? t("A viewer reads documents, wiki pages and skills of the chosen departments and knowledge types. The MCP key has the same rights.")
                : role === "contributor"
                  ? t("A contributor also sends documents where you choose “View and submit”. A document is used only after a knowledge manager of that department and knowledge type approves it. The MCP key only reads.")
                  : role === "knowledge_manager"
                    ? t("A knowledge manager also uploads, edits and reviews where you choose “View and upload”. The MCP key has the same rights.")
                    : t("An administrator also manages accounts, departments, knowledge types and settings. The MCP key has the same rights.")}
            </p>
            <GrantEditor role={role} departments={departments} types={types} value={grants} onChange={setGrants} />
          </div>

          {role !== "admin" && (
            <SkillSwitches grants={grants} blockedIds={blockedSkillIds} onChange={setBlockedSkillIds} />
          )}

          <div className="flex flex-col gap-2">
            <Label htmlFor="emp-departments">{t("Department (information only, gives no access)")}</Label>
            <Select
              value=""
              onValueChange={(v) => { if (v) setDeptIds((prev) => prev.includes(v) ? prev : [...prev, v]); }}
            >
              <SelectTrigger id="emp-departments" className="bg-background w-full sm:w-64">
                <span className="text-muted-foreground">{t("Add department…")}</span>
              </SelectTrigger>
              <SelectContent className="!w-max min-w-(--anchor-width)">
                {departments
                  .filter((d) => !deptIds.includes(d.id))
                  .map((d) => (
                    <SelectItem key={d.id} value={d.id}>{d.name}</SelectItem>
                  ))}
              </SelectContent>
            </Select>
            {deptIds.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {deptIds.map((id) => {
                  const name = departments.find((d) => d.id === id)?.name ?? id;
                  return (
                    <span
                      key={id}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-secondary text-secondary-foreground text-xs"
                    >
                      {name}
                      <button
                        type="button"
                        onClick={() => setDeptIds((prev) => prev.filter((x) => x !== id))}
                        className="hover:text-destructive transition-colors"
                        aria-label={t("Remove {name}", { name })}
                      >
                        <span aria-hidden="true" className="material-symbols-outlined text-sm leading-none">close</span>
                      </button>
                    </span>
                  );
                })}
              </div>
            )}
          </div>

          {error && (
            <p className="text-destructive text-sm bg-destructive/10 px-3 py-2 rounded-lg">
              {error}
            </p>
          )}

          <div className="flex justify-end gap-2 mt-2">
            <Button
              type="button"
              variant="outline"
              onClick={() => onOpenChange(false)}
            >
              {t("Cancel")}
            </Button>
            <Button
              type="submit"
              disabled={saving}
              className="bg-primary text-primary-foreground hover:bg-primary/90"
            >
              {saving ? t("Saving...") : isEdit ? t("Update") : t("Create")}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
