"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { cn } from "@/lib/utils";
import { useAuth } from "@/lib/auth";
import { api } from "@/lib/api";
import { msg, type Message } from "@/lib/i18n/dictionary";
import { useI18n } from "@/lib/i18n/provider";
import { BrandLogo } from "@/components/layout/brand";
import { LANGUAGES, useLanguageChange } from "@/components/layout/language-switch";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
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
      { label: msg("Ask||menu"), href: "/chat", icon: "forum" },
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
        "group relative flex items-center gap-2 rounded-md px-2 py-[5px] text-[13px] transition-colors max-md:py-2.5 max-md:text-sm duration-100",
        indented && "ml-3",
        active
          ? "bg-sidebar-accent font-semibold text-sidebar-accent-foreground"
          : "text-muted-foreground hover:bg-muted hover:text-foreground"
      )}
    >
      <span
        className={cn(
          "material-symbols-outlined text-[18px] shrink-0",
          active ? "filled" : "text-muted-foreground"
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
      <div className="px-2 py-[3px] text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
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



function UserHeader({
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
        <DropdownMenuTrigger className="flex items-center gap-2.5 rounded-md px-1.5 py-1.5 hover:bg-muted transition-colors cursor-pointer min-w-0 flex-1">
          <span className="material-symbols-outlined text-[20px] text-muted-foreground shrink-0">person</span>
          {user && (
            <div className="flex flex-col items-start min-w-0">
              <span className="max-w-full truncate text-[13px] font-medium leading-tight text-foreground">{user.name}</span>
              <span className="max-w-full truncate text-[11px] leading-tight text-muted-foreground">{label("role", user.role)}</span>
            </div>
          )}
          <span className="material-symbols-outlined text-[14px] text-muted-foreground ml-auto shrink-0">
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

/** Content of the sidebar, shared with the menu on small screens. */
function SidebarContent() {
  const pathname = usePathname();
  const { user, isAdmin } = useAuth();
  const { t } = useI18n();

  const visibleSections = navSections.filter((s) => isAdmin || !s.adminsOnly);

  return (
    <>
      <div aria-hidden className="brand-line" />
      {/* Brand, then the user menu */}
      <div className="pt-2">
        <Link href="/" className="flex items-center gap-3 rounded-md px-3 py-2">
          <BrandLogo className="h-10" />
          <span className="font-heading text-[15px] font-semibold leading-tight text-primary">{t("Knowledge Center")}</span>
        </Link>
        <UserHeader user={user} />
      </div>

      {/* Divider */}
      <div className="mx-3 border-t border-sidebar-border my-1" />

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
      <div className="px-3 py-2 border-t border-sidebar-border">
        <span className="text-[10px] text-muted-foreground font-medium">
          {t("On-Premise · Internal")}
        </span>
      </div>
    </>
  );
}

export function Sidebar() {
  return (
    <nav className="hidden md:flex flex-col h-full w-[240px] shrink-0 bg-sidebar border-r border-sidebar-border">
      <SidebarContent />
    </nav>
  );
}

/** Opens the sidebar as a panel. Use the path as `key`, so that a new page closes it. */
export function MobileMenu() {
  const [open, setOpen] = useState(false);
  const { t } = useI18n();

  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger
        aria-label={t("Menu")}
        className="flex size-10 shrink-0 items-center justify-center rounded-md text-foreground hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="material-symbols-outlined">menu</span>
      </SheetTrigger>
      <SheetContent side="left" showCloseButton={false} className="gap-0 bg-sidebar data-[side=left]:w-[280px]">
        <SheetTitle className="sr-only">{t("Menu")}</SheetTitle>
        <nav
          className="flex min-h-0 flex-1 flex-col"
          // A link to the page that is already open does not change the path
          onClick={(e) => { if ((e.target as Element).closest("a")) setOpen(false); }}
        >
          <SidebarContent />
        </nav>
      </SheetContent>
    </Sheet>
  );
}
