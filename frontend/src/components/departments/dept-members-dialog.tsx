"use client";

import Link from "next/link";
import React, { useEffect, useState, useCallback } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { grantLabel } from "@/components/employees/grant-editor";
import { EmptyState } from "@/components/shared/empty-state";
import type { Grant } from "@/lib/access";
import { useI18n } from "@/lib/i18n/provider";

type Employee = {
  id: string;
  name: string;
  email: string;
  role: string;
  grants: Grant[];
  department_ids: string[];
};

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  deptId: string;
  deptName: string;
};

export function DeptMembersDialog({ open, onOpenChange, deptId, deptName }: Props) {
  const { t, label } = useI18n();
  const [allEmployees, setAllEmployees] = useState<Employee[]>([]);
  const [selectedEmpId, setSelectedEmpId] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const loadEmployees = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api<{ items: Employee[] }>("/api/employees?page_size=500");
      setAllEmployees(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to load"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (!open) return;
    setError("");
    setSelectedEmpId("");
    loadEmployees();
  }, [open, deptId, loadEmployees]);

  const handleAdd = async () => {
    if (!selectedEmpId) return;
    setSaving(true);
    setError("");
    try {
      await api(`/api/employees/${selectedEmpId}/departments`, {
        method: "POST",
        body: { department_id: deptId },
      });
      setSelectedEmpId("");
      await loadEmployees();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to add member"));
    } finally {
      setSaving(false);
    }
  };

  const handleRemove = async (empId: string) => {
    setError("");
    try {
      await api(`/api/employees/${empId}/departments/${deptId}`, {
        method: "DELETE",
      });
      await loadEmployees();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Failed to remove member"));
    }
  };

  const members = allEmployees.filter((e) => e.department_ids.includes(deptId));
  const available = allEmployees.filter((e) => !e.department_ids.includes(deptId));
  // Admins have access everywhere, their stored rights change nothing
  const withAccess = allEmployees
    .filter((e) => e.role !== "admin")
    .map((e) => ({ ...e, grants: e.grants.filter((g) => g.department_id === deptId) }))
    .filter((e) => e.grants.length > 0);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-xl max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="text-xl">{t("People — {name}", { name: deptName })}</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-5 mt-1">
          {error && (
            <p className="text-destructive text-sm bg-destructive/10 px-3 py-2 rounded-lg">{error}</p>
          )}

          {/* Read-only: rights are set per person */}
          <section className="border border-border rounded-xl bg-card overflow-hidden">
            <h3 className="bg-muted/50 px-4 py-2 border-b border-border text-xs font-semibold uppercase tracking-wider text-muted-foreground">
              {t("Who has access ({n})", { n: withAccess.length })}
            </h3>
            {withAccess.length === 0 ? (
              <p className="px-4 py-3 text-sm text-muted-foreground">
                {loading ? t("Loading...") : t("Only administrators have access to this department.")}
              </p>
            ) : (
              <ul className="divide-y divide-border max-h-60 overflow-y-auto">
                {withAccess.map((e) => (
                  <li key={e.id} className="px-4 py-3">
                    <Link
                      href={`/employees?search=${encodeURIComponent(e.email)}`}
                      className="text-sm font-medium hover:text-primary hover:underline"
                    >
                      {e.name}
                    </Link>
                    <span className="text-xs text-muted-foreground"> · {label("role", e.role)}</span>
                    <ul className="mt-1 text-xs text-muted-foreground">
                      {e.grants.map((g) => (
                        <li key={g.knowledge_type_id}>
                          {g.knowledge_type_name}: {t(grantLabel(e.role, g))}
                        </li>
                      ))}
                    </ul>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <p className="text-xs text-muted-foreground -mt-3">
            {t("Administrators have access to everything. To change rights, open the person on the Employees page.")}
          </p>

          <h3 className="text-sm font-medium">{t("Department members (information only, gives no access)")}</h3>

          {/* Add member */}
          <div className="flex gap-2 items-center">
            <Select value={selectedEmpId} onValueChange={(v) => setSelectedEmpId(v ?? "")}>
              <SelectTrigger className="bg-background flex-1">
                {selectedEmpId ? (
                  <span className="truncate">
                    {(() => {
                      const emp = available.find((e) => e.id === selectedEmpId);
                      return emp ? `${emp.name} — ${emp.email}` : selectedEmpId;
                    })()}
                  </span>
                ) : (
                  <SelectValue placeholder={t("Select employee to add...")} />
                )}
              </SelectTrigger>
              <SelectContent>
                {available.map((e) => (
                  <SelectItem key={e.id} value={e.id}>
                    {e.name} — {e.email}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Button
              disabled={saving || !selectedEmpId}
              onClick={handleAdd}
              className="bg-primary text-primary-foreground shrink-0"
            >
              {saving
                ? <span className="material-symbols-outlined animate-spin text-sm">progress_activity</span>
                : t("Add")}
            </Button>
          </div>

          {/* Member list */}
          <div className="border border-border rounded-xl bg-card overflow-hidden">
            <div className="bg-muted/50 px-4 py-2 border-b border-border">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                {t("Current Members ({n})", { n: members.length })}
              </h3>
            </div>

            {loading ? (
              <div className="flex justify-center py-8">
                <span className="material-symbols-outlined animate-spin text-muted-foreground">progress_activity</span>
              </div>
            ) : members.length === 0 ? (
              <div className="p-4">
                <EmptyState icon="group_off" title={t("No members")} description={t("No employees are assigned to this department yet.")} />
              </div>
            ) : (
              <div className="flex flex-col divide-y divide-border max-h-60 overflow-y-auto">
                {members.map((m) => (
                  <div key={m.id} className="flex items-center justify-between px-4 py-3 hover:bg-secondary/20">
                    <div className="flex flex-col">
                      <span className="text-sm font-medium">{m.name}</span>
                      <span className="text-xs text-muted-foreground">{m.email}</span>
                    </div>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => handleRemove(m.id)}
                      className="text-muted-foreground hover:text-destructive"
                      aria-label={t("Remove {name} from {department}", { name: m.name, department: deptName })}
                    >
                      <span className="material-symbols-outlined text-sm">close</span>
                    </Button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
