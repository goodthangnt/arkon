import React from "react";
import { useI18n, type I18n } from "@/lib/i18n/provider";
import { Source } from "./types";

/** Times in messages of the server are in UTC. */
function withLocalTimes(message: string, formatDateTime: I18n["formatDateTime"]) {
  return message.replace(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z/g, (time) => formatDateTime(time));
}

export function StatusDot({ source }: { source: Source }) {
  const { label, serverText, formatDateTime } = useI18n();
  const colors: Record<string, string> = {
    ready: "bg-green-500",
    processing: "bg-yellow-500",
    error: "bg-destructive",
    pending: "bg-muted-foreground",
    plan_ready: "bg-blue-500",
    awaiting_approval: "bg-orange-500",
    awaiting_review: "bg-amber-500",
    rejected: "bg-destructive",
  };

  const status = source.status;
  const highlight = status === "plan_ready" || status === "awaiting_approval";
  const rawMessage = status === "error"
    ? source.error_message ?? source.progress_message
    : status === "processing" || status === "pending" ? source.progress_message : null;
  // Translate first: the templates of the server messages expect the time as it was sent
  const message = status === "rejected"
    ? source.error_message // the reason, written by the person who refused the document
    : withLocalTimes(serverText(rawMessage), formatDateTime);

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-1.5">
        <span className={`w-2 h-2 rounded-full ${colors[status] || colors.pending}`} />
        <span className={`text-xs ${highlight ? (status === "plan_ready" ? "text-blue-700 font-medium" : "text-orange-700 font-medium") : "text-muted-foreground"}`}>
          {label("sourceStatus", status)}
        </span>
        {status === "processing" && source.progress !== undefined && (
          <span className="text-xs text-muted-foreground">({source.progress}%)</span>
        )}
      </div>
      {message && (
        <span
          className={`text-[10px] ${status === "rejected" ? "line-clamp-3 whitespace-normal break-words" : "truncate"} max-w-[150px] ${status === "error" || status === "rejected" ? "text-destructive" : "text-muted-foreground"}`}
          title={message}
        >
          {message}
        </span>
      )}
    </div>
  );
}
