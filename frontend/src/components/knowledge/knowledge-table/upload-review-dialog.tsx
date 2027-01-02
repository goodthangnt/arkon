"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import type { Source } from "./types";
import { webAddress } from "@/lib/web-address";

/** Approve or refuse the document of a contributor, after a look at the original. */
export function UploadReviewDialog({ source, onClose, onDone }: {
  source: Source;
  onClose: () => void;
  onDone: () => void;
}) {
  const { t, formatDateTime } = useI18n();
  const [originalUrl, setOriginalUrl] = useState<string | null>(webAddress(source.url));
  const [refusing, setRefusing] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (source.url) return;
    let current = true;
    api<{ download_url: string | null }>(`/api/sources/${source.id}`)
      .then((detail) => { if (current) setOriginalUrl(detail.download_url); })
      .catch((err) => { if (current) setError(err instanceof Error ? err.message : t("Failed to load")); });
    return () => { current = false; };
  }, [source.id, source.url, t]);

  const send = async (action: "approve-upload" | "reject-upload") => {
    setBusy(true);
    setError("");
    try {
      await api(`/api/sources/${source.id}/${action}`, {
        method: "POST",
        // What was shown here; the server refuses when the sender changed it meanwhile
        body: { updated_at: source.updated_at, ...(action === "reject-upload" && { reason }) },
      });
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Action failed"));
      setBusy(false);
    }
  };

  const facts = [
    [t("Sent by"), source.contributed_by_name || t("Unknown")],
    [t("Sent on"), formatDateTime(source.created_at)],
    [t("Departments"), source.department_names?.join(", ") || "—"],
    [t("Knowledge Type"), source.knowledge_type_name || "—"],
    [t("File"), source.url || source.file_name || "—"],
  ];

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="sm:max-w-lg max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="text-xl break-words pr-6">{source.title || source.file_name}</DialogTitle>
          <DialogDescription>
            {t("This document waits for your approval. After it, the document is processed, and people with access to these departments and this type can use it.")}
          </DialogDescription>
        </DialogHeader>

        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
          {facts.map(([name, value]) => (
            <div key={name} className="contents">
              <dt className="text-muted-foreground">{name}</dt>
              <dd className="min-w-0 break-words font-medium">{value}</dd>
            </div>
          ))}
        </dl>

        {originalUrl && (
          <a
            href={originalUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline"
          >
            <span aria-hidden="true" className="material-symbols-outlined text-base">open_in_new</span>
            {t("Open the original document")}
          </a>
        )}

        {refusing && (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="refuse-reason">{t("Reason (the sender reads it)")}</Label>
            <Textarea
              id="refuse-reason"
              autoFocus
              rows={3}
              maxLength={2000}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder={t("What must be changed before the document is sent again?")}
            />
          </div>
        )}

        {error && <p role="alert" className="text-destructive text-sm bg-destructive/10 px-3 py-2 rounded-lg">{error}</p>}

        <div className="flex flex-wrap justify-end gap-2">
          {refusing ? (
            <>
              <Button variant="outline" disabled={busy} onClick={() => setRefusing(false)}>{t("Back")}</Button>
              <Button variant="destructive" disabled={busy || !reason.trim()} onClick={() => send("reject-upload")}>
                {t("Refuse the document")}
              </Button>
            </>
          ) : (
            <>
              <Button variant="outline" disabled={busy} onClick={() => setRefusing(true)}>{t("Refuse…")}</Button>
              <Button disabled={busy} onClick={() => send("approve-upload")}>{t("Approve")}</Button>
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
