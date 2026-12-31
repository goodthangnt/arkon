"use client";

import type { ReactNode } from "react";
import { EmptyState } from "@/components/shared/empty-state";
import { useAuth } from "@/lib/auth";
import { useI18n } from "@/lib/i18n/provider";

/** Shows the page only to people who can use it, instead of one full of refused requests. */
export function Restricted({ to, children }: { to: "admins" | "managers"; children: ReactNode }) {
  const { isAdmin, canManage } = useAuth();
  const { t } = useI18n();
  if (to === "admins" ? isAdmin : canManage) return children;
  return (
    <EmptyState
      icon="lock"
      title={to === "admins" ? t("For administrators only") : t("For knowledge managers only")}
      description={t("Your account does not have the right to use this page. Ask an administrator if you need it.")}
    />
  );
}

/** For people without any grant, who would otherwise see unexplained empty lists. */
export function NoAccessYet() {
  const { t } = useI18n();
  return (
    <EmptyState
      icon="lock"
      title={t("You have no access yet")}
      description={t("An administrator decides which departments and knowledge types you can see. Ask them to give you access.")}
    />
  );
}
