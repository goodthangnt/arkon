"use client";

import { memo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n/provider";

const SOURCE = "#source-";
const PLUGINS = [remarkGfm];

/** The numbered button of a source. */
export function SourceNumber({ n, active }: { n: number; active?: boolean }) {
  return (
    <span
      className={cn(
        "inline-grid h-[19px] min-w-[19px] place-items-center rounded px-1 text-[11.5px] font-bold",
        active ? "bg-primary text-primary-foreground" : "bg-accent text-accent-foreground",
      )}
    >
      {n}
    </span>
  );
}

/**
 * Text that an AI model wrote. It can repeat what stands in any document, so nothing is
 * loaded from addresses in it: images are left out and links are shown as words.
 */
export const ChatMarkdown = memo(function ChatMarkdown({
  text, activeSource, onSource,
}: {
  text: string;
  activeSource?: number;
  onSource?: (n: number) => void;
}) {
  const { t } = useI18n();
  const components: Components = {
    a: ({ href, children }) => {
      const n = href?.startsWith(SOURCE) ? Number(href.slice(SOURCE.length)) : 0;
      if (!n || !onSource) return <>{children}</>;
      return (
        <button
          type="button"
          aria-label={t("Open source {n}", { n })}
          className="mx-0.5 rounded align-[1px] outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => onSource(n)}
        >
          <SourceNumber n={n} active={activeSource === n} />
        </button>
      );
    },
    img: () => null,
    h1: ({ children }) => <h3 className="mt-4 mb-2 text-base">{children}</h3>,
    h2: ({ children }) => <h3 className="mt-4 mb-2 text-base">{children}</h3>,
    h3: ({ children }) => <h3 className="mt-3.5 mb-2 text-[15px]">{children}</h3>,
    h4: ({ children }) => <h4 className="mt-3 mb-1.5 text-[15px]">{children}</h4>,
    p: ({ children }) => <p className="mb-2.5">{children}</p>,
    ul: ({ children }) => <ul className="mb-2.5 list-disc space-y-1 pl-5">{children}</ul>,
    ol: ({ children, start }) => <ol start={start} className="mb-2.5 list-decimal space-y-1 pl-5">{children}</ol>,
    blockquote: ({ children }) => (
      <blockquote className="my-3 border-l-4 border-border pl-4 text-muted-foreground">{children}</blockquote>
    ),
    hr: () => <hr className="my-5 border-border" />,
    code: ({ children }) => (
      <code className="rounded-sm bg-muted px-1 py-0.5 font-mono text-[0.85em] [pre_&]:bg-transparent [pre_&]:p-0">{children}</code>
    ),
    pre: ({ children }) => (
      <pre className="my-3 overflow-x-auto rounded-lg border border-border bg-card p-3 text-sm">{children}</pre>
    ),
    table: ({ children }) => (
      <div className="mb-3 overflow-x-auto">
        <table className="border-collapse bg-card text-sm tabular-nums">{children}</table>
      </div>
    ),
    th: ({ children, style }) => (
      <th style={style} className="border border-border bg-muted px-3 py-1.5 text-left font-semibold">{children}</th>
    ),
    td: ({ children, style }) => (
      <td style={style} className="min-w-24 border border-border px-3 py-1.5 text-left align-top">{children}</td>
    ),
  };
  const shown = text.replace(/\[\^(\d+)\]/g, `[$1](${SOURCE}$1)`).replace(/<br\s*\/?>/gi, " ");
  return (
    <div className="min-w-0 break-words text-[15px] leading-relaxed">
      <ReactMarkdown remarkPlugins={PLUGINS} components={components}>{shown}</ReactMarkdown>
    </div>
  );
});
