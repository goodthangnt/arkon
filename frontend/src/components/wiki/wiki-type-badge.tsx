import { msg, type Message } from "@/lib/i18n/dictionary";
import { useI18n } from "@/lib/i18n/provider";
import { WikiPageType } from "@/types/wiki";

const TYPE_CONFIG: Record<
  WikiPageType,
  { icon: string; color: string; bg: string }
> = {
  entity: { icon: "article", color: "#165d9a", bg: "rgba(22,93,154,0.1)" },
  concept: { icon: "article", color: "#475569", bg: "rgba(71,85,105,0.1)" },
  topic: { icon: "article", color: "#115e59", bg: "rgba(17,94,89,0.1)" },
  source: { icon: "description", color: "#6d4ba3", bg: "rgba(109,75,163,0.1)" },
  index: { icon: "list_alt", color: "#4a5b6b", bg: "rgba(74,91,107,0.1)" },
  log: { icon: "history", color: "#4a5b6b", bg: "rgba(74,91,107,0.1)" },
  hot: { icon: "local_fire_department", color: "#a21caf", bg: "rgba(162,28,175,0.1)" },
};

export function WikiTypeBadge({ type }: { type: string }) {
  const { label } = useI18n();
  const known = Object.hasOwn(TYPE_CONFIG, type) ? type : "concept";
  const cfg = TYPE_CONFIG[known as WikiPageType];
  return (
    <span
      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium"
      style={{ color: cfg.color, backgroundColor: cfg.bg, border: `1px solid ${cfg.color}40` }}
    >
      <span className="material-symbols-outlined" style={{ fontSize: 12 }}>
        {cfg.icon}
      </span>
      {label("wikiPageType", known)}
    </span>
  );
}

export function wikiTypeIcon(type: string): string {
  return TYPE_CONFIG[type as WikiPageType]?.icon ?? "article";
}

export function wikiTypeColor(type: string): string {
  return TYPE_CONFIG[type as WikiPageType]?.color ?? "#4a5b6b";
}

const GROUP_LABELS: Record<string, Message> = {
  entity: msg("Pages"),
  concept: msg("Pages"),
  topic: msg("Pages"),
  source: msg("Sources"),
  index: msg("Index"),
  log: msg("Log"),
  hot: msg("Hot Cache"),
};

/** The heading of a group of pages; show it with `t`. */
export function wikiTypeGroupLabel(type: string): Message {
  // `t` returns a text without a translation unchanged, so an unknown type is shown as it is
  return GROUP_LABELS[type] ?? (type as Message);
}
