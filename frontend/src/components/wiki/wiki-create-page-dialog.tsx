"use client";

import React from "react";
import { useRouter } from "next/navigation";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { MarkdownEditor } from "./markdown-editor";
import { api } from "@/lib/api";
import { refreshWikiPages } from "@/lib/use-wiki-pages";
import { useI18n } from "@/lib/i18n/provider";
import { canCreateIn, uploadTypes } from "@/lib/access";
import { useAuth } from "@/lib/auth";
import { WikiScope, WikiPageDetail } from "@/types/wiki";

const scopeKeyOf = (s: WikiScope) => `${s.scope_type}:${s.scope_id ?? ""}`;

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Pre-selected scope. User can still change it within the dialog. */
  defaultScope: WikiScope;
  /** All scopes the user can read. The list offers those where pages may be created. */
  scopes: WikiScope[];
  /** Optional initial title — used when opening from a knowledge-gap suggestion. */
  defaultTitle?: string;
};

const SELECT =
  "h-9 rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50";

function slugify(s: string): string {
  return s
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .replace(/đ/g, "d")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

export function WikiCreatePageDialog({
  open,
  onOpenChange,
  defaultScope,
  scopes,
  defaultTitle = "",
}: Props) {
  const router = useRouter();
  const { t, label } = useI18n();
  const [title, setTitle] = React.useState(defaultTitle);
  const [slug, setSlug] = React.useState("");
  const [slugTouched, setSlugTouched] = React.useState(false);
  const [types, setTypes] = React.useState<{ id: string; slug: string; name: string }[]>([]);
  const [pickedScope, setPickedScope] = React.useState(scopeKeyOf(defaultScope));
  const [pickedType, setPickedType] = React.useState("");
  const [content, setContent] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const { user, isAdmin } = useAuth();
  const writableScopes = scopes.filter((s) => user && canCreateIn(user, s));
  const scope = writableScopes.find((s) => scopeKeyOf(s) === pickedScope) ?? writableScopes[0];
  const offeredTypes = user ? uploadTypes(user, types, scope?.scope_id ? [scope.scope_id] : []) : [];
  const typeSlug = offeredTypes.some((x) => x.slug === pickedType) ? pickedType : "";

  React.useEffect(() => {
    if (!open) return;
    api<typeof types>("/api/knowledge-types").then(setTypes).catch(() => setTypes([]));
  }, [open]);

  // Auto-derive slug from title until the user edits it manually.
  React.useEffect(() => {
    if (!slugTouched) setSlug(slugify(title));
  }, [title, slugTouched]);

  // Reset on open.
  React.useEffect(() => {
    if (!open) return;
    setTitle(defaultTitle);
    setSlug("");
    setSlugTouched(false);
    setPickedScope(scopeKeyOf(defaultScope));
    setPickedType("");
    setContent("");
    setError(null);
  }, [open, defaultScope, defaultTitle]);

  const submit = async () => {
    if (!title.trim() || !slug.trim() || !content.trim()) {
      setError(t("Title, slug, and content are required."));
      return;
    }
    if (!scope || (!isAdmin && !typeSlug)) {
      setError(t("Choose a knowledge type."));
      return;
    }

    setBusy(true);
    setError(null);
    try {
      const page = await api<WikiPageDetail>("/api/wiki/pages", {
        method: "POST",
        body: {
          slug,
          title,
          page_type: "concept",
          content_md: content,
          scope_type: scope.scope_type,
          scope_id: scope.scope_id,
          knowledge_type_slugs: typeSlug ? [typeSlug] : [],
        },
      });
      refreshWikiPages();
      onOpenChange(false);
      router.push(`/wiki/${page.slug}${scope.scope_id ? `?scopeType=${scope.scope_type}&scopeId=${scope.scope_id}` : ""}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Save failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-3xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>
            {t("Create new page")}
          </DialogTitle>
          <DialogDescription>
            {t("The page is created immediately and added to the index.")}
          </DialogDescription>
        </DialogHeader>

        <div className="grid gap-4 py-2">
          <div className="grid gap-1.5">
            <Label htmlFor="cp-title">{t("Title")}</Label>
            <Input
              id="cp-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={t("e.g. Fire Safety Procedure")}
              autoFocus
            />
          </div>

          <div className="grid gap-1.5">
            <Label htmlFor="cp-slug">
              {t("Slug")} <span className="text-muted-foreground font-normal">{t("(URL identifier)")}</span>
            </Label>
            <Input
              id="cp-slug"
              value={slug}
              onChange={(e) => {
                setSlugTouched(true);
                setSlug(e.target.value);
              }}
              placeholder={t("fire-safety-procedure")}
              className="font-mono text-sm"
            />
          </div>

          <div className="grid gap-1.5">
            <Label htmlFor="cp-scope">{t("Scope")}</Label>
            <select
              id="cp-scope"
              value={scope ? scopeKeyOf(scope) : ""}
              onChange={(e) => setPickedScope(e.target.value)}
              className={SELECT}
            >
              {writableScopes.map((s) => (
                <option key={scopeKeyOf(s)} value={scopeKeyOf(s)}>
                  {s.scope_type === "global" ? label("scope", s.scope_type) : s.name}
                </option>
              ))}
            </select>
          </div>

          <div className="grid gap-1.5">
            <Label htmlFor="cp-type">{t("Knowledge Type")}</Label>
            <select id="cp-type" value={typeSlug} onChange={(e) => setPickedType(e.target.value)} className={SELECT}>
              <option value="" disabled={!isAdmin}>
                {isAdmin ? t("None (only administrators can see the page)") : t("Select type")}
              </option>
              {offeredTypes.map((type) => (
                <option key={type.id} value={type.slug}>{type.name}</option>
              ))}
            </select>
          </div>

          <div className="grid gap-1.5">
            <Label>{t("Content")}</Label>
            <MarkdownEditor
              value={content}
              onChange={setContent}
              placeholder={t("# Overview\n\nUse [[wikilinks]] to reference other pages.")}
              minHeightClass="min-h-[280px]"
            />
          </div>

          {error && <p className="text-sm text-destructive">{error}</p>}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
            {t("Cancel")}
          </Button>
          <Button onClick={submit} disabled={busy} className="gap-1.5">
            {busy ? (
              <span className="material-symbols-outlined text-sm animate-spin">
                progress_activity
              </span>
            ) : (
              <span className="material-symbols-outlined text-sm">
                add
              </span>
            )}
            {t("Create page")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
