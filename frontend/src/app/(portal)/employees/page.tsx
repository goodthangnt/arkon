"use client";

import { useEffect, useState, useCallback } from "react";
import { useSearchParams } from "next/navigation";
import type { Grant, Role } from "@/lib/access";
import { api } from "@/lib/api";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import { EmployeeTable } from "@/components/employees/employee-table";
import { EmployeeDialog } from "@/components/employees/employee-dialog";
import { Restricted } from "@/components/shared/restricted";
import { useI18n } from "@/lib/i18n/provider";

export type Department = {
  id: string;
  name: string;
};

export type Employee = {
  id: string;
  name: string;
  email: string;
  role: Role;
  grants: Grant[];
  blocked_skill_ids: string[];
  department_ids: string[];
  department_names: string[];
  is_active: boolean;
  has_token: boolean;
  last_connected?: string;
};

type PaginatedResponse = {
  items: Employee[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
};

export default function EmployeesPage() {
  return <Restricted to="admins"><Employees /></Restricted>;
}

function Employees() {
  const { t } = useI18n();
  // Set by the link in the list of people with access to a department
  const initialSearch = useSearchParams().get("search") ?? "";
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [departments, setDepartments] = useState<Department[]>([]);
  const [types, setTypes] = useState<Department[]>([]);
  const [loading, setLoading] = useState(true);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editEmployee, setEditEmployee] = useState<Employee | null>(null);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [total, setTotal] = useState(0);
  const [search, setSearch] = useState(initialSearch);
  const pageSize = 20;

  const loadEmployees = useCallback(async (p = 1, s = "") => {
    setLoading(true);
    try {
      const params = new URLSearchParams({ page: String(p), page_size: String(pageSize) });
      if (s) params.set("search", s);
      const data = await api<PaginatedResponse>(`/api/employees?${params}`);
      setEmployees(data.items);
      setTotal(data.total);
      setTotalPages(data.total_pages);
      setPage(data.page);
    } catch {
      setEmployees([]);
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    loadEmployees(1, initialSearch);
    api<Department[]>("/api/departments").then(setDepartments).catch(() => {});
    api<Department[]>("/api/knowledge-types").then(setTypes).catch(() => {});
  }, [loadEmployees, initialSearch]);

  const handleCreate = () => {
    setEditEmployee(null);
    setDialogOpen(true);
  };

  const handleEdit = (emp: Employee) => {
    setEditEmployee(emp);
    setDialogOpen(true);
  };

  const handleSearch = (q: string) => {
    setSearch(q);
    setPage(1);
    loadEmployees(1, q);
  };

  return (
    <>
      <PageHeader
        title={t("Employees")}
        description={t("Manage accounts, their rights and MCP access tokens.")}
        action={
          <Button
            onClick={handleCreate}
            className="bg-primary text-primary-foreground hover:bg-primary/90"
          >
            <span className="material-symbols-outlined text-base mr-1">
              person_add
            </span>
            {t("Add Employee")}
          </Button>
        }
      />

      <EmployeeTable
        employees={employees}
        loading={loading}
        onEdit={handleEdit}
        onRefresh={() => loadEmployees(page, search)}
        page={page}
        totalPages={totalPages}
        total={total}
        onPageChange={(p) => { setPage(p); loadEmployees(p, search); }}
        search={search}
        onSearch={handleSearch}
      />

      <EmployeeDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        employee={editEmployee}
        departments={departments}
        types={types}
        onSaved={() => loadEmployees(page, search)}
      />
    </>
  );
}
