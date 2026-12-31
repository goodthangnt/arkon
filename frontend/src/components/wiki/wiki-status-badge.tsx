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
    classes: "border-[#a8977e]/40 text-[#8a7a62] bg-[#a8977e]/8 hover:bg-[#a8977e]/15",
  },
  developing: {
    description: msg("Still growing as more documents are added."),
    classes: "border-[#d4872e]/40 text-[#c07522] bg-[#d4872e]/8 hover:bg-[#d4872e]/15",
  },
  mature: {
    description: msg("Well-supported knowledge that is mostly complete."),
    classes: "border-[#2e8b8b]/40 text-[#1f7a7a] bg-[#2e8b8b]/8 hover:bg-[#2e8b8b]/15",
  },
  evergreen: {
    description: msg("Core knowledge that is lasting and highly reliable."),
    classes: "border-[#3a8a3f]/40 text-[#2d7a32] bg-[#3a8a3f]/10 hover:bg-[#3a8a3f]/18",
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
