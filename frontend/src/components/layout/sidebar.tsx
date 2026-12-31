"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import Image from "next/image";
import { usePathname, useRouter } from "next/navigation";
import { cn } from "@/lib/utils";
import { useAuth } from "@/lib/auth";
import { api } from "@/lib/api";
import { msg, type Message } from "@/lib/i18n/dictionary";
import { useI18n } from "@/lib/i18n/provider";
import { LANGUAGES, useLanguageChange } from "@/components/layout/language-switch";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { NotificationBell } from "@/components/notifications/notification-bell";

/* ─── Types ─── */

type NavItem = {
  label: Message;
  href: string;
  icon: string;
  managersOnly?: boolean;
};

type NavSection = {
  id: string;
  label: Message;
  adminsOnly?: boolean;
  items: NavItem[];
};



/* ─── Navigation Config ─── */

const navSections: NavSection[] = [
  {
    id: "org-knowledge",
    label: msg("Org Knowledge"),
    items: [
      { label: msg("Documents"), href: "/knowledge", icon: "description" },
      { label: msg("Wiki"), href: "/wiki", icon: "auto_stories" },
      { label: msg("Reviews"), href: "/wiki/review", icon: "fact_check", managersOnly: true },
      { label: msg("AI Skills"), href: "/skills", icon: "bolt" },
    ],
  },
  {
    id: "organization",
    label: msg("Organization"),
    adminsOnly: true,
    items: [
      { label: msg("Departments"), href: "/departments", icon: "domain" },
      { label: msg("Employees"), href: "/employees", icon: "group" },
    ],
  },
  {
    id: "system",
    label: msg("System"),
    adminsOnly: true,
    items: [
      { label: msg("Audit Log"), href: "/audit", icon: "policy" },
      { label: msg("Settings"), href: "/settings", icon: "settings" },
    ],
  },
];

/* ─── Hooks ─── */

function useGroupToggle(groupId: string, defaultOpen: boolean) {
  const key = `sidebar-group-${groupId}`;
  const [open, setOpen] = React.useState(() => {
    if (typeof window === "undefined") return defaultOpen;
    const stored = localStorage.getItem(key);
    return stored === null ? defaultOpen : stored === "true";
  });

  const toggle = () =>
    setOpen((v) => {
      const next = !v;
      localStorage.setItem(key, String(next));
      return next;
    });

  return [open, toggle] as const;
}

/* ─── Helpers ─── */

/** All static nav hrefs — used by isActive to pick the longest prefix match
 *  so nested links (e.g. /wiki/review) don't also activate their parent (/wiki). */
const ALL_NAV_HREFS = navSections.flatMap((s) => s.items.map((i) => i.href));

function isActive(href: string, pathname: string) {
  if (href === "/") return pathname === "/";
  if (!(pathname === href || pathname.startsWith(href + "/"))) return false;
  // A more specific sibling matched — defer to it.
  return !ALL_NAV_HREFS.some(
    (other) =>
      other !== href &&
      other.startsWith(href + "/") &&
      (pathname === other || pathname.startsWith(other + "/")),
  );
}



/* ─── Sub-components ─── */

function SidebarNavItem({
  item,
  pathname,
  indented = false,
}: {
  item: NavItem;
  pathname: string;
  indented?: boolean;
}) {
  const { isAdmin } = useAuth();
  const { t } = useI18n();
  const active = isActive(item.href, pathname) || (item.href === "/wiki" && pathname === "/" && !isAdmin);

  return (
    <Link
      href={item.href}
      className={cn(
        "group relative flex items-center gap-2 rounded-md px-2 py-[5px] text-[13px] transition-colors duration-100",
        indented && "ml-3",
        active
          ? "bg-black/[0.04] font-semibold text-foreground"
          : "text-muted-foreground hover:bg-black/[0.03] hover:text-foreground"
      )}
    >
      <span
        className={cn(
          "material-symbols-outlined text-[18px] shrink-0",
          active ? "filled text-foreground" : "text-muted-foreground/70 group-hover:text-muted-foreground"
        )}
        style={{ fontVariationSettings: active ? "'FILL' 1, 'wght' 300, 'GRAD' 0, 'opsz' 20" : "'FILL' 0, 'wght' 300, 'GRAD' 0, 'opsz' 20" }}
      >
        {item.icon}
      </span>
      <span className="truncate">{t(item.label)}</span>
    </Link>
  );
}

/** Static section — always expanded, no toggle */
function SidebarStaticSection({
  section,
  pathname,
}: {
  section: NavSection;
  pathname: string;
}) {
  const { canManage } = useAuth();
  const { t } = useI18n();
  const visibleItems = section.items.filter((i) => canManage || !i.managersOnly);

  return (
    <div className="mt-4 first:mt-0">
      {/* Section label */}
      <div className="px-2 py-[3px] text-[11px] font-semibold uppercase tracking-wider text-muted-foreground/60">
        {t(section.label)}
      </div>

      {/* Items — always visible */}
      <div className="mt-[2px] space-y-[1px]">
        {visibleItems.map((item) => (
          <SidebarNavItem key={item.href} item={item} pathname={pathname} indented />
        ))}
      </div>
    </div>
  );
}



function OrgHeader({
  user,
}: {
  user: { name: string; role: string } | null;
}) {
  const router = useRouter();
  const { logout } = useAuth();
  const { language, t, label } = useI18n();
  const { change, failed } = useLanguageChange();

  const handleLogout = () => {
    logout();
    router.push("/login");
  };

  return (
    <div className="px-2 py-1 mb-1 flex items-center gap-1">
      <DropdownMenu>
        <DropdownMenuTrigger className="flex items-center gap-2.5 rounded-md px-1.5 py-1.5 hover:bg-black/[0.03] transition-colors cursor-pointer min-w-0 flex-1">
          <Image
            src="/logo.png"
            alt="Arkon"
            width={24}
            height={24}
            className="shrink-0 rounded-[4px]"
          />
          <div className="flex flex-col items-start min-w-0">
            <span className="text-[15px] font-semibold text-primary truncate leading-tight font-heading">
              Arkon
            </span>
            {user && (
              <span className="text-[10px] text-muted-foreground/70 truncate leading-tight">
                {user.name} · {label("role", user.role)}
              </span>
            )}
          </div>
          <span className="material-symbols-outlined text-[14px] text-muted-foreground/50 ml-auto shrink-0">
            arrow_drop_down
          </span>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-56">
          {user && (
            <>
              <div className="px-3 py-2">
                <p className="text-sm font-medium">{user.name}</p>
                <p className="text-xs text-muted-foreground">{label("role", user.role)}</p>
              </div>
              <DropdownMenuSeparator />
            </>
          )}
          <DropdownMenuItem onClick={() => router.push("/profile")}>
            <span className="material-symbols-outlined mr-2 text-base">person</span>
            {t("Profile")}
          </DropdownMenuItem>
          {LANGUAGES.filter(({ code }) => code !== language).map(({ code, name }) => (
            <DropdownMenuItem key={code} lang={code} closeOnClick={false} onClick={() => change(code)}>
              <span className="material-symbols-outlined mr-2 text-base">language</span>
              {name}
            </DropdownMenuItem>
          ))}
          {failed && (
            <p role="alert" className="px-3 py-1 text-xs text-destructive">{t("The language could not be changed.")}</p>
          )}
          <DropdownMenuItem onClick={handleLogout} className="text-destructive">
            <span className="material-symbols-outlined mr-2 text-base">logout</span>
            {t("Sign out")}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      {/* Notification bell — sits in the sidebar header because the portal
          layout has no top header bar. */}
      <NotificationBell />
    </div>
  );
}

/* ─── Main Sidebar ─── */

export function Sidebar() {
  const pathname = usePathname();
  const { user, isAdmin } = useAuth();
  const { t } = useI18n();

  const visibleSections = navSections.filter((s) => isAdmin || !s.adminsOnly);

  return (
    <nav className="hidden md:flex flex-col h-full w-[240px] shrink-0 bg-[#f7f5f2] border-r border-black/[0.04]">
      {/* Org Header + User */}
      <div className="pt-2">
        <OrgHeader user={user} />
      </div>

      {/* Divider */}
      <div className="mx-3 border-t border-black/[0.04] my-1" />

      {/* Navigation */}
      <div className="flex-1 overflow-y-auto overflow-x-hidden px-2 py-1 sidebar-scrollbar">
        {/* Dashboard */}
        {isAdmin && (
          <SidebarNavItem
            item={{ label: msg("Dashboard"), href: "/", icon: "dashboard" }}
            pathname={pathname}
          />
        )}



        {/* Static sections — no collapse */}
        {visibleSections.map((section) => (
          <SidebarStaticSection
            key={section.id}
            section={section}
            pathname={pathname}
          />
        ))}
      </div>

      {/* Bottom meta */}
      <div className="px-3 py-2 border-t border-black/[0.04]">
        <span className="text-[10px] text-muted-foreground/40 font-medium">
          {t("On-Premise · Internal")}
        </span>
      </div>
    </nav>
  );
}
