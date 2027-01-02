"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n/provider";
import { Icon, IconButton } from "./icon";
import type { ConversationEntry } from "./types";

export function ConversationList({
  entries, more, current, onOpen, onNew, onHide, onDelete, onMore,
}: {
  entries: ConversationEntry[] | null;
  more: boolean;
  current: string | null;
  onOpen: (id: string) => void;
  onNew: () => void;
  onHide: () => void;
  onDelete: (id: string) => Promise<void>;
  onMore: () => void;
}) {
  const { t } = useI18n();
  const [asked, setAsked] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function remove(id: string) {
    setBusy(true);
    await onDelete(id);
    setBusy(false);
    setAsked(null);
  }

  return (
    <>
      <div className="flex items-center gap-1.5">
        <Button size="lg" className="flex-1 font-semibold" onClick={onNew}>
          <Icon name="add" />
          {t("New question")}
        </Button>
        <IconButton icon="left_panel_close" label={t("Hide the chat history")} onClick={onHide} />
      </div>
      <h2 className="px-2 pt-3 pb-1 font-sans text-[11px] tracking-wider text-muted-foreground uppercase">{t("Recent")}</h2>
      {entries?.length === 0 && (
        <p className="px-2 text-[13px] text-muted-foreground">{t("Your conversations appear here. Only you can read them.")}</p>
      )}
      <ul className="flex flex-col gap-0.5">
        {entries?.map((entry) =>
          asked === entry.id ? (
            <li key={entry.id} className="grid gap-2 rounded-lg border border-border bg-card p-2.5 text-[13px]">
              {t("Delete this conversation with its files? This cannot be undone.")}
              <div className="flex gap-2">
                <Button size="sm" variant="destructive" disabled={busy} onClick={() => void remove(entry.id)}>{t("Delete")}</Button>
                <Button size="sm" variant="outline" disabled={busy} autoFocus onClick={() => setAsked(null)}>{t("Keep it")}</Button>
              </div>
            </li>
          ) : (
            <li
              key={entry.id}
              className={cn(
                "flex items-center rounded-md hover:bg-muted",
                entry.id === current && "bg-accent font-semibold text-accent-foreground",
              )}
            >
              <button
                type="button"
                aria-current={entry.id === current || undefined}
                title={entry.title}
                className="min-w-0 flex-1 truncate rounded-md px-2 py-1.5 text-left text-[13px] outline-none focus-visible:ring-2 focus-visible:ring-ring max-md:py-2.5"
                onClick={() => onOpen(entry.id)}
              >
                {entry.title}
              </button>
              <IconButton icon="delete" label={t("Delete the conversation")} onClick={() => setAsked(entry.id)} />
            </li>
          ),
        )}
      </ul>
      {more && <Button variant="ghost" onClick={onMore}>{t("Show more")}</Button>}
    </>
  );
}
