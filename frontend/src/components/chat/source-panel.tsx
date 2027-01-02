"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { buttonVariants } from "@/components/ui/button";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n/provider";
import { sourcePlace } from "./answer";
import { ChatMarkdown } from "./chat-markdown";
import { IconButton } from "./icon";
import type { ChatSource, OpenSource } from "./types";

type SourceText = ChatSource & {
  slug?: string;
  scope_type?: string;
  scope_id?: string | null;
  passages: { label: string; text: string; cited: boolean }[];
};

function fullText(source: SourceText): string | null {
  if (source.kind === "source") return `/wiki/source/${source.id}`;
  if (source.kind !== "page" || !source.slug) return null;
  const scope = source.scope_id ? `?scopeType=${source.scope_type}&scopeId=${source.scope_id}` : "";
  return `/wiki/${source.slug}${scope}`;
}

/** The cited passage as it is stored today. Mount it with a key per source. */
export function SourcePanel({ open, onClose }: { open: OpenSource; onClose: () => void }) {
  const i18n = useI18n();
  const { t } = i18n;
  const [source, setSource] = useState<SourceText | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let stale = false;
    async function load() {
      try {
        const found = await api<SourceText>(`/api/chat/messages/${open.messageId}/sources/${open.n}`);
        if (!stale) setSource(found);
      } catch (e) {
        if (!stale) setError(e instanceof Error ? e.message : t("Action failed"));
      }
    }
    void load();
    return () => {
      stale = true;
    };
  }, [open, t]);

  const href = source && fullText(source);
  return (
    <aside
      aria-label={t("Source")}
      className={cn(
        "flex min-h-0 min-w-0 flex-col border-border bg-card",
        "max-xl:absolute max-xl:z-20 max-xl:shadow-xl",
        "max-md:inset-x-0 max-md:bottom-0 max-md:h-[72%] max-md:rounded-t-2xl max-md:border-t",
        "md:max-xl:inset-y-0 md:max-xl:right-0 md:max-xl:w-[380px] md:border-l xl:w-[350px] xl:shrink-0",
      )}
    >
      <header className="flex items-start gap-2 border-b border-border p-3.5">
        <div className="min-w-0 flex-1 break-words">
          <h2 className="text-[15px]">{source?.title ?? t("Source")}</h2>
          {source && <small className="text-muted-foreground">{sourcePlace(i18n, source)}</small>}
        </div>
        <IconButton icon="close" label={t("Close")} onClick={onClose} autoFocus />
      </header>
      <div tabIndex={0} className="min-h-0 flex-1 overflow-y-auto p-3.5 outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset">
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {!source && !error && <p className="text-sm text-muted-foreground">{t("Loading…")}</p>}
        {source?.passages.map((passage, i) => (
          <div
            key={i}
            ref={passage.cited ? (node) => node?.scrollIntoView({ block: "nearest" }) : undefined}
            className={cn("mb-3 text-sm", passage.cited ? "rounded-md border-l-4 border-[#fbe400] bg-[#fffbe0] px-3 py-2" : "px-4 text-muted-foreground")}
          >
            <ChatMarkdown text={passage.text} />
          </div>
        ))}
      </div>
      {href && (
        <footer className="border-t border-border p-3.5">
          <Link href={href} target="_blank" className={buttonVariants({ size: "lg" })}>{t("Open the full text")}</Link>
        </footer>
      )}
    </aside>
  );
}
