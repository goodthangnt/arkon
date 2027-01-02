"use client";

import { useEffect } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";
import { BrandLogo } from "@/components/layout/brand";
import { LanguageSwitch } from "@/components/layout/language-switch";
import { MobileMenu, Sidebar } from "@/components/layout/sidebar";
import { useI18n } from "@/lib/i18n/provider";

export default function PortalLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { user, loading } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const { t } = useI18n();

  useEffect(() => {
    if (!loading && !user) {
      router.push("/login");
    }
  }, [user, loading, router]);

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <div className="flex flex-col items-center gap-3">
          <span className="material-symbols-outlined text-4xl text-primary animate-spin">
            progress_activity
          </span>
          <span className="text-sm text-muted-foreground">{t("Loading...")}</span>
        </div>
      </div>
    );
  }

  if (!user) return null;

  return (
    <div className="h-dvh flex bg-background overflow-hidden">
      <Sidebar />
      <main className="flex-1 flex flex-col h-dvh overflow-hidden min-w-0">
        {/* Small screens have no sidebar; its content opens from the menu button */}
        <div className="md:hidden flex flex-wrap items-center justify-between gap-2 border-b border-border bg-card px-2 py-2">
          <div className="flex items-center gap-2">
            <MobileMenu key={pathname} />
            <BrandLogo className="h-8" />
            <span className="font-heading text-sm font-semibold text-primary">{t("Knowledge Center")}</span>
          </div>
          <LanguageSwitch />
        </div>
        {/* The chat fills the window and scrolls inside */}
        <div
          className={pathname === "/chat"
            ? "flex min-h-0 w-full flex-1 overflow-hidden"
            : "p-6 md:p-8 lg:p-10 pt-4! w-full flex-1 min-h-0 flex flex-col gap-8 overflow-y-auto"}
        >
          {children}
        </div>
      </main>
    </div>
  );
}
