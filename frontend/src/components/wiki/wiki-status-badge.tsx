"use client";

import React from "react";
import { cn } from "@/lib/utils";
import { msg, type Message } from "@/lib/i18n/dictionary";
import { useI18n } from "@/lib/i18n/provider";

export type WikiStatus = "seed" | "developing" | "mature" | "evergreen";

const STATUS_CONFIGS: Record<
  WikiStatus,
  {
    description: Message;
    classes: string;
  }
> = {
  seed: {
    description: msg("Early knowledge that was just added to the system."),
    classes: "border-[#64748b]/40 text-[#475569] bg-[#64748b]/8 hover:bg-[#64748b]/15",
  },
  developing: {
    description: msg("Still growing as more documents are added."),
    classes: "border-[#b45309]/40 text-[#92400e] bg-[#b45309]/8 hover:bg-[#b45309]/15",
  },
  mature: {
    description: msg("Well-supported knowledge that is mostly complete."),
    classes: "border-[#0e7490]/40 text-[#155e75] bg-[#0e7490]/8 hover:bg-[#0e7490]/15",
  },
  evergreen: {
    description: msg("Core knowledge that is lasting and highly reliable."),
    classes: "border-[#15803d]/40 text-[#166534] bg-[#15803d]/10 hover:bg-[#15803d]/18",
  },
};

export function WikiStatusBadge({
  status,
  className,
}: {
  status: WikiStatus | string;
  className?: string;
}) {
  const { t, label } = useI18n();
  const normStatus = status?.toLowerCase() ?? "";
  const known = (Object.hasOwn(STATUS_CONFIGS, normStatus) ? normStatus : "seed") as WikiStatus;
  const config = STATUS_CONFIGS[known];

  return (
    <div
      className={cn(
        "inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full border text-[10px] font-medium tracking-wide select-none transition-colors cursor-help",
        config.classes,
        className
      )}
      title={t(config.description)}
    >
      <span className="w-1 h-1 rounded-full bg-current" />
      {label("wikiStatus", known)}
    </div>
  );
}
